"""Spike S1: the base-version oracle with existing tests as carriers.

Run the *pre-change* tests against the base source and against the head source,
record every call into the changed functions, and compare call by call. The
output is a deterministic behaviour-change report. No LLM is involved anywhere.

What can become a blocking `error` here (plan section 7.2):
  regress  a pre-change test that passed on base (twice) fails on head
  safe     same recorded input, base returned normally, head raises
Everything else is reported as `changed` and blocks nothing.
"""
from __future__ import annotations

import json
import os
from collections import defaultdict
from pathlib import Path

from .common import WORK, git, classify, run_budgeted, own
from .envsetup import repo_dir
from .runner import pytest_env, pytest_cmd, PLUGIN_DIR
from .units import changed_files, commit_units


def to_targets(d: Path, pairs):
    """pairs: iterable of (relative file, qualname). Nested functions are not supported by the spike."""
    return [dict(file=str((d / f).resolve()), qualname=q, key=f"{f}::{q}") for f, q in pairs]


def trace_run(name, d, targets, test_args, tag, budget=300, max_calls=25):
    tdir = WORK / "trace" / name
    tdir.mkdir(parents=True, exist_ok=True)
    tfile, ofile = tdir / f"{tag}.targets.json", tdir / f"{tag}.jsonl"
    tfile.write_text(json.dumps(targets))
    if ofile.exists():
        ofile.unlink()
    env = pytest_env(name, extra_pythonpath=[PLUGIN_DIR])
    env.update(EVC_TRACE_TARGETS=str(tfile), EVC_TRACE_OUT=str(ofile), EVC_TRACE_MAX_CALLS=str(max_calls))
    args = list(test_args)
    if len(args) > 40:  # long node-id lists go through an argument file (pytest >= 8.2)
        af = tdir / f"{tag}.args"
        af.write_text("\n".join(args))
        args = [f"@{af}"]
    own(tdir)
    rc, out, el, trunc = run_budgeted(pytest_cmd(name) + ["-q", "-p", "evc_trace", *args], d, env, budget)
    calls, outcomes = defaultdict(list), {}
    if ofile.exists():
        for line in ofile.read_text().splitlines():
            r = json.loads(line)
            if "outcome" in r:
                # a failure in setup/teardown overrides a passing call
                if r["outcome"] != "passed" or r["t"] not in outcomes:
                    outcomes[r["t"]] = r["outcome"]
            else:
                calls[(r["t"], r["f"])].append(r)
    for v in calls.values():
        v.sort(key=lambda r: r["i"])
    return dict(calls=dict(calls), outcomes=outcomes, rc=rc, s=round(el, 1), truncated=trunc, tail=out[-600:])


def _out(r):
    return (r.get("k"), r.get("v"), tuple(r.get("y", ())))


def unstable_calls(b1, b2):
    """Calls whose recording differs between two runs of the same base: never usable as evidence."""
    bad = set()
    for ck in set(b1["calls"]) | set(b2["calls"]):
        x, y = b1["calls"].get(ck, []), b2["calls"].get(ck, [])
        for i in range(max(len(x), len(y))):
            if i >= len(x) or i >= len(y) or x[i]["a"] != y[i]["a"] or _out(x[i]) != _out(y[i]):
                bad.add((ck, i))
    return bad


def compare(base, head, unstable=frozenset()):
    """Call-by-call comparison. Returns per-function statistics and witnesses."""
    per = defaultdict(lambda: dict(compared=0, same=0, changed=0, new_raise=0, drift=0, unstable=0,
                                   missing_in_head=0, signature_changed=False, witnesses=[]))
    for ck, bcalls in base["calls"].items():
        test, func = ck
        st = per[func]
        hcalls = head["calls"].get(ck, [])
        for i, b in enumerate(bcalls):
            if (ck, i) in unstable:
                st["unstable"] += 1
                continue
            if i >= len(hcalls):
                st["missing_in_head"] += 1
                continue
            h = hcalls[i]
            if b["a"].keys() != h["a"].keys():
                # The signature changed: compare on the parameters both versions have.
                st["signature_changed"] = True
                common = b["a"].keys() & h["a"].keys()
                same_input = all(b["a"][k] == h["a"][k] for k in common)
            else:
                same_input = b["a"] == h["a"]
            if not same_input:
                # Inputs differ, so an upstream change reached this call: not attributable here.
                st["drift"] += len(bcalls) - i
                break
            st["compared"] += 1
            if _out(b) == _out(h):
                st["same"] += 1
                continue
            st["changed"] += 1
            new_raise = h.get("k") == "raise" and b.get("k") != "raise"
            st["new_raise"] += new_raise
            if len(st["witnesses"]) < 5 or (new_raise and len(st["witnesses"]) < 8):
                st["witnesses"].append(dict(test=test, call=i, args=b["a"], base=_fmt(b), head=_fmt(h),
                                            new_raise=new_raise))
    return {k: v for k, v in per.items()}


def _fmt(r):
    k = r.get("k")
    if k == "return":
        return r.get("v")
    if k == "raise":
        return "raises " + str(r.get("v"))
    return f"{k} yields={list(r.get('y', []))[:10]}"


def regressions(b1, b2, head):
    """Pre-change tests that passed twice on base and do not pass on head."""
    return sorted(t for t, o in head["outcomes"].items()
                  if o == "failed" and b1["outcomes"].get(t) == "passed" and b2["outcomes"].get(t, "passed") == "passed")


def put_base_tests(d, base, head):
    """Make the head checkout use the pre-change tests: agent-edited tests are not trusted as carriers."""
    for st, path in changed_files(d, base, head):
        if classify(path) in {"py-test", "test-data"}:
            if st == "A":
                try:
                    (d / path).unlink()
                except OSError:
                    pass
            else:
                git(d, "checkout", "-q", base, "--", path, check=False)


def _exists_at(d, rev, rel, qualname):
    import ast
    from .mutate import find_function
    try:
        return find_function(ast.parse(git(d, "show", f"{rev}:{rel}")), qualname) is not None
    except (RuntimeError, SyntaxError):
        return False


def s1_commit(name, base, head, budget=300, test_args=()):
    d = repo_dir(name)
    units, _, _ = commit_units(d, base, head)
    funcs = [(u.file, u.qualname) for u in units if u.kind == "function" and u.probe_lines]
    report = dict(base=base, head=head, changed_functions=[f"{f}::{q}" for f, q in funcs], errors=[], functions={})
    if not funcs:
        report["note"] = "no changed function with executable lines"
        return report
    targets = to_targets(d, funcs)
    try:
        git(d, "checkout", "-f", "-q", base)
        b1 = trace_run(name, d, targets, test_args, f"{head[:8]}.b1", budget)
        hit = sorted({t for (t, f) in b1["calls"] if "::" in t})
        report["carriers"] = len(hit)
        report["base_run_s"] = b1["s"]
        if not hit:
            report["note"] = "no pre-change test reaches the changed functions: no carrier, oracle not run"
            return report
        hit = hit[:400]
        b1 = dict(b1, calls={ck: v for ck, v in b1["calls"].items() if ck[0] in set(hit)})
        b2 = trace_run(name, d, targets, hit, f"{head[:8]}.b2", budget)
        git(d, "checkout", "-f", "-q", head)
        put_base_tests(d, base, head)
        h = trace_run(name, d, targets, hit, f"{head[:8]}.h", budget)
        report["head_run_s"] = h["s"]
        unstable = unstable_calls(b1, b2)
        per = compare(b1, h, unstable)
        report["functions"] = per
        for t in regressions(b1, b2, h):
            report["errors"].append(dict(claim="regress", test=t))
        for func, st in per.items():
            for w in st["witnesses"]:
                if w["new_raise"]:
                    report["errors"].append(dict(claim="safe", function=func, **w))
        new = {f"{f}::{q}" for f, q in funcs if not _exists_at(d, base, f, q)}
        report["new_functions"] = sorted(new)
        report["no_carrier"] = [f"{f}::{q}" for f, q in funcs if f"{f}::{q}" not in per and f"{f}::{q}" not in new]
    finally:
        git(d, "checkout", "-f", "-q", head)
    return report


def render(report, repro="evc0 s1"):
    """Text in the diagnostic format of plan section 7.5."""
    lines = []
    for e in report.get("errors", []):
        if e["claim"] == "regress":
            lines.append(f"error[regress] {e['test']}: 변경 전 테스트가 기준 버전에서 통과하고 변경 후 실패한다")
        else:
            lines.append(f"error[safe] {e['function']}: 기준 버전에서 정상이던 입력이 예외를 낸다")
            lines.append(f"  witness  args={e['args']}   base: {e['base']}   head: {e['head']}")
            lines.append(f"  origin   {e['test']} (변경 전 테스트가 운반한 입력, 호출 #{e['call']})")
            lines.append("  oracle   base-version")
    if not report.get("errors"):
        lines.append("no errors.")
    for func, st in report.get("functions", {}).items():
        if st["changed"]:
            lines.append(f"  changed     {func}: 비교한 호출 {st['compared']}개 중 {st['changed']}개에서 결과가 달라짐")
            for w in st["witnesses"][:2]:
                if not w["new_raise"]:
                    lines.append(f"              예: args={w['args']}  base: {w['base']}  head: {w['head']}")
        elif st["compared"]:
            lines.append(f"  unchanged   {func}: 비교한 호출 {st['compared']}개 모두 같은 결과")
        if st["drift"] or st["unstable"]:
            lines.append(f"              (비교 제외: 입력이 달라진 호출 {st['drift']}, 불안정한 호출 {st['unstable']})")
    for f in report.get("new_functions", []):
        lines.append(f"  unverified  {f}: 기준 버전에 없는 새 함수다 (기준 버전 오라클 없음)")
    for f in report.get("no_carrier", []):
        lines.append(f"  unverified  {f}: 변경 전 테스트가 이 함수를 호출하지 않는다 (오라클 실행 불가)")
    if report.get("note"):
        lines.append("  note        " + report["note"])
    return "\n".join(lines)
