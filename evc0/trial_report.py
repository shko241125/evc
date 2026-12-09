"""Summarise results/trial_inline/*.json (the real-commit replay) as Markdown.

    python3 -m evc0.trial_report
"""
from __future__ import annotations

import json
import statistics as st
import sys
from collections import Counter

from .common import RESULTS

BLOCK, CONFIRM = {"syntax", "regress", "crash"}, {"pinned", "integrity"}


def gate(kinds):
    return "block" if kinds & BLOCK else "confirm" if kinds & CONFIRM else "inform" if kinds else "clean"


def pct(xs, p):
    return sorted(xs)[min(len(xs) - 1, int(p * len(xs)))]


def compare(old_dir: str, new_dir: str):
    """The same commits replayed by two versions: did the time and the verdicts move?"""
    def load(d):
        out = {}
        for f in sorted((RESULTS / d).glob("*.json")):
            for r in json.loads(f.read_text()):
                if len(r.get("runs", ())) == 2:
                    out[(r["repo"], r["sha"])] = r
        return out
    old, new = load(old_dir), load(new_dir)
    both = sorted(set(old) & set(new))
    print(f"commits in both: {len(both)} (old {len(old)}, new {len(new)})")
    for i, label in ((0, "cold"), (1, "warm")):
        a = [old[k]["runs"][i]["wall_s"] for k in both]
        b = [new[k]["runs"][i]["wall_s"] for k in both]
        ratios = sorted(y / x for x, y in zip(a, b) if x > 0)
        print(f"{label}: median {st.median(a):.1f} s -> {st.median(b):.1f} s; per-commit ratio median {st.median(ratios):.2f}, "
              f"p90 {pct(ratios, .9):.2f}, max {max(ratios):.2f}; total {sum(a):.0f} s -> {sum(b):.0f} s ({sum(b) / sum(a):.2f}x)")
    kinds = Counter(d["kind"] for k in both for d in new[k]["diagnostics"])
    print("new kinds:", {k: kinds[k] for k in ("leak", "growth", "policy") if kinds[k]} or "none of leak/growth/policy")
    bal = [new[k]["stats"].get("balance") for k in both if new[k]["stats"].get("balance")]
    print(f"balance: compared in {len(bal)} commits, tests {sum(b['tests'] for b in bal)}, candidates "
          f"{sum(b['candidates'] for b in bal)} (in {sum(1 for b in bal if b['candidates'])} commits), "
          f"confirmed leak {sum(b['leak'] for b in bal)}, growth {sum(b['growth'] for b in bal)}")
    print("gate old:", dict(Counter(gate({d["kind"] for d in old[k]["diagnostics"]}) for k in both)))
    print("gate new:", dict(Counter(("block" if any(d["gate"] == "block" for d in new[k]["diagnostics"]) else
                                     "confirm" if any(d["gate"] == "confirm" for d in new[k]["diagnostics"]) else
                                     "inform" if new[k]["diagnostics"] else "clean") for k in both)))
    for k in both:
        for d in new[k]["diagnostics"]:
            if d["gate"] == "block" or d["kind"] in ("leak", "growth"):
                print(f"  {k[0]} {k[1][:8]} {d['gate']} {d['kind']}: {d['message'][:150]}")
                for line in d["detail"][:3]:
                    print(f"      . {str(line)[:170]}")


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "--compare":
        return compare(sys.argv[2], sys.argv[3])
    rows = []
    for f in sorted((RESULTS / "trial_inline").glob("*.json")):
        rows += json.loads(f.read_text())
    ok = [r for r in rows if len(r.get("runs", ())) == 2]
    cold = [r["runs"][0]["wall_s"] for r in ok]
    warm = [r["runs"][1]["wall_s"] for r in ok]
    gates = Counter(gate({d["kind"] for d in r["diagnostics"]}) for r in ok)
    fn = sum(r["stats"].get("functions", 0) for r in ok)
    cmp_ = sum(r["stats"].get("compared", 0) for r in ok)
    print(f"commits {len(rows)} (errors {len(rows) - len(ok)}), repositories {len({r['repo'] for r in ok})}")
    print(f"gate: {dict(gates)}")
    print(f"cold: median {st.median(cold):.1f} s, p90 {pct(cold, .9):.1f} s, max {max(cold):.1f} s")
    print(f"warm: median {st.median(warm):.1f} s, p90 {pct(warm, .9):.1f} s, max {max(warm):.1f} s")
    print("warm within: " + ", ".join(f"{lim} s: {sum(w <= lim for w in warm)}/{len(warm)}" for lim in (5, 15, 30, 60)))
    print(f"changed functions {fn}, compared call by call {cmp_} ({100 * cmp_ // max(fn, 1)}%)")
    print(f"scope: {dict(Counter(r['stats'].get('scope') or r['stats'].get('behavior') for r in ok))}")
    print(f"commits with a budget note: {sum(any(d['symbol'].startswith('<budget') for d in r['diagnostics']) for r in ok)}, "
          f"with unsteady tests: {sum(bool(r['stats'].get('unsteady_tests')) for r in ok)}, "
          f"no test ran at base: {sum(r['stats'].get('behavior') == 'no tests ran at base' for r in ok)}")
    print()
    print("| repository | commits | cold median (s) | warm median (s) | block | confirm | inform | clean |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for repo in sorted({r["repo"] for r in ok}):
        rs = [r for r in ok if r["repo"] == repo]
        g = Counter(gate({d["kind"] for d in r["diagnostics"]}) for r in rs)
        print(f"| {repo} | {len(rs)} | {st.median(r['runs'][0]['wall_s'] for r in rs):.0f} | "
              f"{st.median(r['runs'][1]['wall_s'] for r in rs):.0f} | {g['block']} | {g['confirm']} | {g['inform']} | {g['clean']} |")
    for r in ok:
        for d in r["diagnostics"]:
            if d["kind"] in BLOCK:
                print(f"\nBLOCK {r['repo']} {r['sha'][:8]} {d['kind']}: {d['message'][:160]}  | {r['subject'][:60]}")


if __name__ == "__main__":
    main()
