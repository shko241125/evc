"""Summarise results/trial_inline/*.json (the real-commit replay) as Markdown.

    python3 -m evc0.trial_report
"""
from __future__ import annotations

import json
import statistics as st
from collections import Counter

from .common import RESULTS

BLOCK, CONFIRM = {"syntax", "regress", "crash"}, {"pinned", "integrity"}


def gate(kinds):
    return "block" if kinds & BLOCK else "confirm" if kinds & CONFIRM else "inform" if kinds else "clean"


def pct(xs, p):
    return sorted(xs)[min(len(xs) - 1, int(p * len(xs)))]


def main():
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
