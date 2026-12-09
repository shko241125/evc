"""The one check every surface calls: evidence about the uncommitted change in a git repository.

check() returns a report (schema 4):
  root, head, seconds, stats
  diagnostics[]   what to show at a line: kind, gate, file, line, message, detail, related, id, fingerprint
  functions[]     one record per changed function: status, counts, witnesses, executed/missed changed lines
  removed[]       functions and files that exist at HEAD and are gone now
"""
from __future__ import annotations

import ast
import fcntl
import json
import os
import subprocess
import sys
import time
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path

from . import behavior, contracts, integrity, outcomes, policy
from .gitio import (changed_paths, git, is_test_path, head_hunks, head_sha, in_test_dir, is_conftest, named_like_test, show_head)
from .model import Diag, sort_key
from .units import Unit, diff_file

SCHEMA = 5

# Function status, strongest first. A function gets the strongest one that applies.
#   regress       an untouched pre-change test that reaches it fails
#   pinned        a pre-change test that reaches it fails, and the change touched that test
#   crash         same input: base returned, head raises, the carrying test still passes
#   changed       same input, different result
#   same          every compared call gave the same result
#   uncomparable  it was called, but no call could be compared (inputs drifted or unstable)
#   no-carrier    no pre-change test executes it
#   new-executed / new-unexecuted   the function does not exist at HEAD
#   pending       behaviour was not checked in this run
STATUS_ORDER = ["regress", "pinned", "crash", "changed", "same", "uncomparable", "no-carrier",
                "new-executed", "new-unexecuted", "pending"]

# A changed non-Python file with one of these endings may be read by the code under test.
DATA_SUFFIXES = {".json", ".toml", ".yaml", ".yml", ".cfg", ".ini", ".csv", ".xml", ".html", ".jinja", ".j2",
                 ".sql", ".txt", ".env"}


def state_dir(root: Path) -> Path:
    d = root / ".evc"
    d.mkdir(exist_ok=True)
    gi = d / ".gitignore"
    if not gi.exists():
        gi.write_text("*\n")           # evc's own files never show up in `git status`
    return d


@contextmanager
def repo_lock(root: Path):
    """One check at a time per repository: the hook, the editor and the CLI share .evc/cache."""
    f = open(state_dir(root) / "lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(f, fcntl.LOCK_UN)
        f.close()


# --- acknowledgements -----------------------------------------------------------------------------
def load_acks(root: Path, sha: str) -> dict:
    """{finding id: fingerprint} confirmed by a human for the change on top of this HEAD.

    An acknowledgement covers one finding with one content. After a commit, or when the same place
    shows a different finding, it no longer applies.
    """
    try:
        data = json.loads((root / ".evc" / "acks.json").read_text())
        return data["acks"] if isinstance(data, dict) and data.get("head") == sha else {}
    except (OSError, ValueError, KeyError):
        return {}


def save_acks(root: Path, sha: str, acks: dict):
    (state_dir(root) / "acks.json").write_text(json.dumps(dict(head=sha, acks=acks)))


def drop_acked(diags, acks):
    kept = [d for d in diags if not (d.gate == "confirm" and acks.get(d.id) == d.fingerprint)]
    return kept, len(diags) - len(kept)


# --- parsing --------------------------------------------------------------------------------------
def _parses(src: str):
    try:
        ast.parse(src)
        return None
    except SyntaxError as e:
        return (e.lineno or 1, e.msg)


def _parses_with(py: str, sources: dict) -> dict | None:
    """Ask the project's interpreter, which may know newer syntax than the one running evc."""
    code = ("import ast, json, sys\nsrc = json.load(sys.stdin)\nout = {}\n"
            "for k, v in src.items():\n"
            "    try:\n        ast.parse(v); out[k] = None\n"
            "    except SyntaxError as e:\n        out[k] = [e.lineno or 1, e.msg]\n"
            "print(json.dumps(out))\n")
    try:
        p = subprocess.run([py, "-c", code], input=json.dumps(sources), capture_output=True, text=True, timeout=30)
        return json.loads(p.stdout) if p.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def syntax_findings(root: Path, changes, sources) -> tuple[list[Diag], set]:
    """Syntax errors the change introduced, and the set of files this process cannot analyse.

    A file that did not parse at HEAD either (a template, a linter fixture) is not a finding.
    """
    bad = {p: err for p, src in sources.items() if (err := _parses(src))}
    if not bad:
        return [], set()
    opaque = set(bad)
    py = behavior.python_for(root)
    if os.path.realpath(py) != os.path.realpath(sys.executable):
        verdict = _parses_with(py, {p: sources[p] for p in bad})
        if verdict is not None:
            bad = {p: tuple(v) for p, v in verdict.items() if v}
    status = dict((p, s) for s, p in changes)
    diags = []
    for p, (line, msg) in bad.items():
        base_src = None if status.get(p) == "A" else show_head(root, p)
        if base_src is not None and _parses(base_src):
            continue                      # already unparseable before the change
        diags.append(Diag("syntax", p, line, f"구문 오류: {msg}", symbol="<file>"))
    return diags, opaque


# --- which side of the change is a file on --------------------------------------------------------
def test_side(path: str, base_src: str | None, head_src: str | None) -> bool:
    """Is this file part of the tests (the reference) rather than the code under test?

    conftest.py and anything in a tests/ directory are. A file merely *named* test_x.py elsewhere
    is only if it actually defines tests: app/test_mode.py with no test function is production code.
    """
    if is_conftest(path) or in_test_dir(path):
        return True
    if named_like_test(path):
        src = base_src if base_src is not None else head_src
        return bool(src and integrity.tests_in(src))
    return False


def check_file_fast(root: Path, path: str, entry: str = "human") -> list[Diag]:
    """Sub-second checks on one file: does it parse, and if it is a test file, was it weakened."""
    try:
        diags = _file_fast(root, path)
        status = "D" if not (root / path).is_file() else ("M" if show_head(root, path) is not None else "A")
        kept = policy.apply(root, [(status, path)], diags, entry, os.environ.get("EVC_PROFILE"))[0]
        return [d for d in kept if d.kind != "note"]
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return []                      # no commit yet, a tool that hangs: the edit hook must stay quiet


def _file_fast(root: Path, path: str) -> list[Diag]:
    full = root / path
    if not path.endswith(".py"):
        try:
            status = "D" if not full.is_file() else ("M" if show_head(root, path) is not None else "A")
            diags = outcomes.fast(root, [(status, path)]) + contracts.fast(root, [(status, path)])
            if not diags:
                return []
            kept, _ = drop_acked(diags, load_acks(root, head_sha(root)))
            return kept
        except (RuntimeError, OSError, subprocess.SubprocessError):
            return []                  # no commit yet, a tool that hangs: the edit hook must stay quiet
    src = full.read_text(errors="replace") if full.is_file() else None
    base_src = show_head(root, path)
    if src is not None:
        diags, _ = syntax_findings(root, [("M" if base_src is not None else "A", path)], {path: src})
        if diags:
            return diags
    if test_side(path, base_src, src):
        diags = integrity.check_test_file(path, base_src, src)
        kept, _ = drop_acked(diags, load_acks(root, head_sha(root)))
        return kept
    return []


# --- the check ------------------------------------------------------------------------------------
def check(root: Path, budget: float = 60.0, with_behavior: bool = True, entry: str = "human",
          profile: str | None = None, execution: str | None = None) -> dict:
    """entry: who is asking, by the way they came in (a hook: "agent"; editor and command line: "human").
    profile: a profile asked for on top of that; it can make the check stricter, never laxer.
    execution: what evc may run of the project (policy.EXECUTION); it can only narrow the project's own."""
    root = Path(root).resolve()
    with repo_lock(root):
        return _check(root, budget, with_behavior, entry, profile or os.environ.get("EVC_PROFILE"), execution)


def remember(root: Path, sha: str, diags, acked=()):
    """Per kind, which findings were seen and which a person lifted: what `evc rules --stats` counts.
    Bookkeeping: whatever is wrong with the file, a check goes on."""
    try:
        f = state_dir(root) / "history.json"
        try:
            hist = json.loads(f.read_text())
        except (OSError, ValueError):
            hist = {}
        if not isinstance(hist, dict):
            hist = {}
        for bucket, items in (("seen", [(d.kind, d.id) for d in diags if d.kind != "note"]), ("acked", list(acked))):
            table = hist.get(bucket)
            if not isinstance(table, dict):
                table = hist[bucket] = {}
            for kind, fid in items:
                keys = table.get(kind)
                if not isinstance(keys, list):
                    keys = table[kind] = []
                key = f"{sha[:10]}:{fid}"
                if key not in keys:
                    keys.append(key)
                    del keys[:-5000]
        f.write_text(json.dumps(hist))
    except Exception:
        pass


def _check(root: Path, budget: float, with_behavior: bool, entry: str = "human", profile: str | None = None,
           execution: str | None = None) -> dict:
    t0 = time.time()
    sha = head_sha(root)
    changes = changed_paths(root)
    try:
        pol = policy.at_head(root)
    except Exception:
        pol = policy.Policy()
    scope = policy.execution(pol, execution)
    held = None if scope == "run" else []       # a list: nothing of the project is executed; what was left out
    stats = dict(changed_files=len(changes), functions=0, compared=0, unchanged=0, behavior="not needed")

    sources, base_sources = {}, {}
    for status, path in changes:
        if path.endswith(".py"):
            if status != "D":
                try:
                    sources[path] = (root / path).read_text(errors="replace")
                except OSError:
                    pass
            if status != "A":
                base_sources[path] = show_head(root, path)
    diags, opaque = syntax_findings(root, changes, sources)
    broken = {d.file for d in diags}

    side = {path: test_side(path, base_sources.get(path), sources.get(path)) for _, path in changes}
    status_of_path = {path: status for status, path in changes}
    # Kept out of the changed copy the pre-change tests run in: the test side of the change. A new
    # module that is not itself a test is let in even under a tests/ or testing/ directory: it cannot
    # change what the old tests do, and the changed code may import it (app/testing/clock.py).
    withhold = {p for p, is_test in side.items() if is_test and not (
        status_of_path[p] == "A" and p.endswith(".py") and not named_like_test(p) and not is_conftest(p))}

    # --- the test side: was it weakened, and which pre-change tests did the change touch --------
    added_tests = set()
    for status, path in changes:
        if status == "A" and side[path] and path in sources and path not in opaque:
            added_tests.update(integrity.tests_in(sources[path]) or {})
    edited: dict[str, set] = {}
    for status, path in changes:
        if not (side[path] and path.endswith(".py")) or status == "A":
            continue
        base_src = base_sources.get(path)
        head_src = None if status == "D" or path in opaque else sources.get(path)
        if path not in opaque:
            diags += integrity.check_test_file(path, base_src, head_src, moved_to=added_tests)
        edited[path] = integrity.edited_tests(base_src, head_src)

    # --- the code side: what changed -----------------------------------------------------------
    units: list[Unit] = []
    removed: list[dict] = []
    wide = False                       # may any test be affected, not only those that call a changed function
    for status, path in changes:
        if side[path]:
            continue
        if not path.endswith(".py"):
            if status != "A" and Path(path).suffix.lower() in DATA_SUFFIXES:
                wide = True            # a data or configuration file the code may read
            continue
        if status == "D":
            wide = True
            removed.append(dict(file=path, qualname=None))
            continue
        if path in opaque:
            wide = True
            continue
        base_src = base_sources.get(path)
        if base_src is not None and _parses(base_src):
            base_src, wide = None, True          # HEAD's version does not parse here: treat as new, check widely
        file_units, file_wide, gone = diff_file(path, base_src, sources[path], head_hunks(root, path))
        units += file_units
        wide = wide or file_wide
        removed += [dict(file=path, qualname=q) for q in gone]
    stats["functions"] = len(units)
    functions = {f"{u.file}::{u.qualname}": _fn_record(u) for u in units}

    # Other languages, and Python's type checker where the project uses one (evc/outcomes.py).
    try:
        diags += outcomes.check(root, sha, changes, budget, stats, full=with_behavior, held=held)
    except Exception as e:
        diags.append(Diag("note", changes[0][1] if changes else "", 1, f"검사 중 오류: {e!r}"[:300], symbol="<outcomes>"))
    # Contracts next to single-file programs (evc/contracts.py): HEAD's, on the code before and after.
    try:
        diags += contracts.fast(root, changes)
        if with_behavior:
            why = "" if held is None else f"실행 범위가 {scope} 다"
            found = contracts.check(root, sha, changes, stats, hold=why,
                                    broken={d.file for d in diags if d.kind in ("syntax", "compile")})
            if held is not None and found:
                held.append(f"계약 {sum(1 for d in found if d.symbol == '<contract>')}개")
            diags += found
    except Exception as e:
        diags.append(Diag("note", changes[0][1] if changes else "", 1, f"계약 검사 중 오류: {e!r}"[:300], symbol="<contracts>"))
    has_python = any(p.endswith(".py") for _, p in changes) or bool(
        git(root, "ls-files", "--", "*.py", check=False).strip())
    if not has_python:
        units, wide = [], False            # no Python here: nothing for the Python engine to run

    src_broken = any(not side.get(p, False) for p in broken)
    if with_behavior and (units or wide) and held is not None:
        held.append("Python 테스트와 동작 비교")
        stats["behavior"] = f"held ({scope})"
    elif with_behavior and (units or wide) and not src_broken:
        try:
            diags += _behavior(root, sha, changes, units, wide, withhold, edited, budget, stats, functions,
                               pol.resources, t0)
        except Exception as e:                  # the check must never break the editor or the agent
            diags.append(Diag("note", _anchor(units, changes, side)[0], 1, f"동작 비교 중 오류: {e!r}"[:300],
                              symbol="<behavior>"))
            stats["behavior"] = "error"
    elif (units or wide) and src_broken:
        stats["behavior"] = "skipped (syntax error)"
    elif units or wide:
        stats["behavior"] = "skipped (fast)"

    stats["execution"] = dict(mode=scope, held=held or [])
    if held:
        why = ("격리 제공자가 아직 없어 프로젝트의 코드를 실행하지 않았다" if scope == "isolated"
               else "프로젝트의 코드를 실행하지 않았다")
        diags.append(Diag("note", changes[0][1] if changes else "", 1, f"실행 범위 {scope}: {why}. 보류한 것: "
                          f"{', '.join(held)}. 보류한 검사는 통과한 것이 아니다", symbol="<held>"))
    try:
        diags, stats["policy"] = policy.apply(root, changes, diags, entry, profile, pol)
    except Exception as e:                  # the kinds keep their built-in gates; nothing is let through
        diags.append(Diag("note", policy.FILE, 1, f"정책을 적용하지 못했다. 기본 단계를 쓴다: {e!r}"[:300], symbol="<policy-error>"))
        stats["policy"] = dict(profile=entry, source="기본값 (정책 적용 실패)", suppressed=0, off=0)
    remember(root, sha, diags)
    diags, acked = drop_acked(diags, load_acks(root, sha))
    diags = sorted(diags, key=sort_key)
    report = dict(schema=SCHEMA, root=str(root), head=sha, seconds=round(time.time() - t0, 2),
                  stats=dict(stats, acknowledged=acked),
                  diagnostics=[d.to_json() for d in diags],
                  functions=sorted(functions.values(), key=lambda f: (f["file"], f["line"])),
                  removed=removed)
    (state_dir(root) / "last.json").write_text(json.dumps(report, indent=1, ensure_ascii=False))
    report["_diags"] = diags
    return report


def _fn_record(u: Unit) -> dict:
    return dict(file=u.file, qualname=u.qualname, line=u.lineno, status="pending", new=u.new,
                compared=0, changed=0, carriers=0, failing_tests=[], witnesses=[],
                changed_lines=dict(executed=[], missed=[], unknown=sorted(u.probes)))


def _raise(rec, status):
    """Give a function the stronger of its current status and `status`."""
    if STATUS_ORDER.index(status) < STATUS_ORDER.index(rec["status"]):
        rec["status"] = status


def _anchor(units, changes, side):
    """Where to put a finding that belongs to the change as a whole."""
    if units:
        return units[0].file, units[0].lineno
    for want_py in (True, False):         # this engine's findings are about Python files, if any changed
        for status, path in changes:
            if not side.get(path) and status != "D" and (path.endswith(".py") or not want_py):
                return path, 1
    return changes[0][1], 1


def _test_name(nodeid: str):
    """'tests/test_a.py::TestX::test_y[case]' -> ('tests/test_a.py', 'TestX.test_y')."""
    file, _, rest = nodeid.partition("::")
    return file, rest.split("[")[0].replace("::", ".")


def _test_location(root: Path, nodeid: str):
    """Where the carrying test lives now, for 'go to' links. None if the file is gone."""
    file, name = _test_name(nodeid)
    try:
        tree = ast.parse((root / file).read_text(errors="replace"))
    except (OSError, SyntaxError):
        return None
    leaf = name.split(".")[-1]
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == leaf:
            return dict(file=file, line=node.lineno, message=f"입력을 운반한 테스트 {name}")
    return dict(file=file, line=1, message=f"입력을 운반한 테스트 {name} (지금은 이 파일에 없다)")


LEFT = {"fds": "열린 파일", "threads": "스레드", "children": "자식 프로세스"}
GRACE = 2.0      # seconds; the same number the recorder plugin waits (evc_trace.GRACE)


def _size(n: int) -> str:
    return f"{n / 1_000_000:.1f}MB" if n >= 1_000_000 else f"{n / 1000:.1f}KB" if n >= 1000 else f"{n}B"


def _left_behind(root, sha, head, py, flags, base, h, ev, called_by, by_unit, anchor, budget, stats, resources, files):
    """leak and growth: what pre-change tests leave behind after the change that they did not before.

    A cheap count taken around every test picks out candidates; those are run again alone on both
    versions, twice each, and measured carefully. Only what the second run leaves, more of it on the
    changed code than on HEAD, is reported; a leak has to show in two such measurements."""
    mg = resources["memory_growth"]
    worth = max(50, min(300, mg["bytes"] // 300))
    order = list(h["balance"])
    ok = [t for t in order if t in base and ev["outcomes"].get(t) == "passed" and h["outcomes"].get(t) == "passed"]
    okset = set(ok)
    cands, signalled = {}, set()                 # signalled: more files, threads or processes in the cheap count
    for i, t in enumerate(order):
        if t not in okset:
            continue
        hb, bb = h["balance"][t], base[t]
        # not clamped at zero: a test that used to close what an earlier one opened (-1) and no longer does (0)
        more = sum(hb[m] - bb[m] for m in LEFT if m in hb and m in bb and hb[m] > bb[m])
        if more:
            signalled.add(t)
            cands[t] = (more, 0)
        pages = hb.get("rss", 0) - max(bb.get("rss", 0), 0)
        blocks = hb["blocks"] - max(bb["blocks"], 0) if "blocks" in hb and "blocks" in bb and hb.get("span") == bb.get("span") else 0
        if (blocks >= worth and hb["blocks"] >= 1.5 * max(bb["blocks"], 1)) or pages * 4096 >= max(mg["bytes"], 1_000_000):
            # with a large heap memory is measured per group of tests: any test of the group may be the one
            for g in order[max(0, i - hb.get("span", 1) + 1): i + 1]:
                if g in okset:
                    cands[g] = max(cands.get(g, (0, 0)), (cands.get(g, (0, 0))[0], max(blocks, pages)))
    stats["balance"] = dict(tests=len(ok), candidates=len(cands), leak=0, growth=0, collections=h.get("forced_gc", 0))
    if not cands:
        return []
    picked = sorted(cands, key=lambda t: cands[t], reverse=True)[:40]
    if len(cands) > len(picked):
        stats["balance"]["cut"] = len(cands) - len(picked)
    small = max(10.0, budget / 3)
    hd, what, bd, cut_off = behavior.confirm_balance(root, sha, head, py, flags, picked, small)

    def more_left(a, b):
        return {m: (max(b[m], 0), a[m]) for m in LEFT if m in a and m in b and a[m] > max(b[m], 0)} if a and b else {}

    leaking = {t: more_left(hd.get(t), bd.get(t)) for t in picked}
    leaking = {t: res for t, res in leaking.items() if res}
    if leaking:
        # A leak can stop an agent. It has to show the same way a second time: what a pool or a timer
        # happens to do in one run is not evidence.
        hd2, _, bd2, cut2 = behavior.confirm_balance(root, sha, head, py, flags, sorted(leaking), small)
        cut_off = cut_off or cut2
        for t in list(leaking):
            again = more_left(hd2.get(t), bd2.get(t))
            leaking[t] = {m: v for m, v in leaking[t].items() if m in again}
            if not leaking[t]:
                del leaking[t]
    leaks, growths = defaultdict(list), defaultdict(list)
    for t in picked:
        a, b = hd.get(t), bd.get(t)
        fkeys = called_by.get(t) or [None]
        if t in leaking:
            leaks[fkeys[0]].append((t, leaking[t]))
        if a is None or b is None:
            continue                         # it did not run twice and pass on both sides: nothing to compare
        before, after = max(b.get("mem", 0), 0), a.get("mem", 0)
        if after - before >= mg["bytes"] and after >= mg["ratio"] * max(before, 1):
            growths[fkeys[0]].append((t, before, after))
    diags = []

    def place(fkey):
        u = by_unit.get(fkey)
        return (u.file, u.lineno, u.qualname + ": ", True) if u else (anchor[0], anchor[1], "", False)

    def about(tests):                         # every file the finding concerns, for path rules
        return sorted(set(files) | {t.split("::")[0] for t in tests})

    def related(tests):
        return [loc for loc in (_test_location(root, t) for t in tests[:3]) if loc]

    for fkey, items in leaks.items():
        file, line, who, at = place(fkey)
        most = {}
        for _, res in items:
            for m, (b, a) in res.items():
                most[m] = max(most.get(m, 0), a - b)
        summary = ", ".join(f"{LEFT[m]} +{n}" for m, n in most.items())
        detail = []
        for t, res in items[:6]:
            parts = []
            for m, (b, a) in res.items():
                names = ", ".join((what.get(t) or {}).get(m, [])[:3])
                parts.append(f"{LEFT[m]} {b} → {a}" + (f" ({names})" if names else ""))
            detail.append(f"{t}: " + "; ".join(parts))
        detail.append(f"테스트를 한 번 더 돌릴 때마다 남는 양이다. 스레드와 프로세스는 {GRACE:.0f}초를 기다린 뒤에 센 것이다")
        tests = [t for t, _ in items]
        diags.append(Diag("leak", file, line, f"{who}이 변경 뒤에는 변경 전 테스트 {len(items)}개가 끝나도 자원이 남는다: {summary}",
                          symbol=f"{fkey or '<change>'}#leak", detail=detail, related=related(tests), at_line=at, files=about(tests)))
    for fkey, items in growths.items():
        file, line, who, at = place(fkey)
        t, before, after = max(items, key=lambda x: x[2] - x[1])
        more = f" 외 {len(items) - 1}개" if len(items) > 1 else ""
        detail = [f"{t}: {_size(b)} → {_size(a)}" for t, b, a in items[:6]]
        sites = (what.get(t) or {}).get("top", [])        # the code under test first, then the tests that fed it
        sites = sorted(sites, key=lambda x: is_test_path(x.replace("<repo>/", "").rsplit(":", 1)[0]))
        detail += [f"남은 메모리를 할당한 곳: {x}" for x in sites]
        tests = [t for t, _, _ in items]
        diags.append(Diag("growth", file, line, f"{who}변경 전 테스트 {t.split('::', 1)[-1]}{more}를 한 번 더 돌릴 때마다 남는 메모리가 "
                          f"{_size(before)}에서 {_size(after)}로 늘었다",
                          symbol=f"{fkey or '<change>'}#growth", detail=detail, related=related(tests), at_line=at, files=about(tests)))
    stats["balance"].update(leak=sum(len(v) for v in leaks.values()), growth=sum(len(v) for v in growths.values()))
    # What the cheap count pointed at and the careful one did not bear out is said, not dropped: it is
    # either set up once and kept (a log file, a pool), or it depends on what ran before.
    unsure = sorted(t for t in signalled if t in picked and t not in leaking)
    if unsure or cut_off or stats["balance"].get("cut"):
        why = []
        if unsure:
            shown = ", ".join(t.split("::", 1)[-1] for t in unsure[:3]) + (" 외" if len(unsure) > 3 else "")
            why.append(f"테스트 {len(unsure)}개({shown})는 끝난 뒤 남는 것이 늘어 보였지만, 단독으로 두 번 돌리니 두 번째에는 "
                       "더 남지 않았다. 한 번 만들어 두고 쓰는 자원이거나, 앞선 테스트에 달린 경우다")
        if cut_off:
            why.append("다시 재는 실행이 시간 안에 끝나지 않아 일부는 재지 못했다")
        if stats["balance"].get("cut"):
            why.append(f"후보가 많아 {stats['balance']['cut']}개는 다시 재지 않았다")
        diags.append(Diag("note", anchor[0], 1, "남는 자원의 비교: " + ". ".join(why), symbol="<balance-unsure>", detail=unsure[:8]))
    return diags


def _behavior(root, sha, changes, units, wide, withhold, edited, budget, stats, functions, resources=None,
              started=None) -> list[Diag]:
    side = {p: (p in withhold) for _, p in changes}
    afile, aline = _anchor(units, changes, side)
    py = behavior.python_for(root)
    ok, reason, flags = behavior.probe_python(py)
    if not ok:
        stats["behavior"] = "unavailable"
        return [Diag("note", afile, 1, "동작 비교를 건너뛰었다: " + reason, symbol="<behavior>")]

    targets_all = sorted((u.file, u.qualname) for u in units)
    targets_base = sorted((u.file, u.qualname) for u in units if not u.new)

    ev, cached = behavior.base_evidence(root, sha, py, flags, targets_base, budget)
    stats.update(base_cached=cached, base_seconds=ev.get("s"))
    diags: list[Diag] = []
    if ev["truncated"]:
        diags.append(Diag("note", afile, 1,
                          f"기준 버전 테스트가 예산 {ev.get('budget', budget):.0f}초 안에 끝나지 않았다. 결과는 부분적이다",
                          symbol="<budget-base>"))
    for n in ev.get("notes", []):
        diags.append(Diag("note", afile, 1, n, symbol="<base-note>"))
    if not ev["outcomes"]:
        stats["behavior"] = "no tests ran at base"
        tail = " ".join(ev.get("tail", "").split())[-160:]
        return diags + [Diag("note", afile, 1, "기준 버전에서 실행된 테스트가 없다. " + tail, symbol="<no-tests>")]

    hit = ev["hit"]
    wide = wide or ev.get("wide", False)
    stats.update(carriers=len(hit), scope="all" if wide else "selected")
    by_unit = {f"{u.file}::{u.qualname}": u for u in units}
    h = None
    if hit or wide:
        head = behavior.snapshot_head(root, sha, changes, withhold)
        h = behavior.run_trace(head, py, flags, targets_all, [] if wide else hit, "h", budget)
        stats["head_seconds"] = h["s"]
        if h["truncated"]:
            diags.append(Diag("note", afile, 1,
                              f"변경 버전 테스트가 예산 {budget:.0f}초 안에 끝나지 않았다. 결과는 부분적이다",
                              symbol="<budget-head>"))
    stats["behavior"] = "ran" if h else "no carrier"

    # --- pre-change tests that no longer pass -------------------------------------------------
    failing = set()
    if h:
        broken_files = set(h["collect_errors"])
        expected = set(ev["outcomes"]) if wide else set(hit)
        for t in expected:
            if ev["outcomes"].get(t) != "passed":
                continue
            ho = h["outcomes"].get(t)
            # No outcome for a test that should have run: its file failed to import, or pytest
            # itself did not get as far as running tests (a conftest that no longer imports).
            if ho == "failed" or (ho is None and (t.split("::")[0] in broken_files or h["aborted"])):
                failing.add(t)
    in_suite_only = set()
    if failing and not h["aborted"]:
        unsteady, in_suite_only = behavior.confirm_failures(
            root, sha, head, py, flags, failing, max(10.0, budget / 3), [] if wide else hit,
            None if h["truncated"] else h["s"])
        if unsteady:
            failing -= unsteady
            stats["unsteady_tests"] = len(unsteady)
            shown = ", ".join(t.split("::", 1)[-1] for t in sorted(unsteady)[:3]) + (" 외" if len(unsteady) > 3 else "")
            diags.append(Diag("note", afile, 1,
                              f"변경 전 테스트 {len(unsteady)}개가 한 번 실패했지만 기록 없이 다시 실행하니 재현되지 않았다: "
                              f"{shown}. 실행 순서나 시간에 따라 달라지는 테스트이거나, evc의 기록이 영향을 준 "
                              f"테스트다. 차단하지 않는다",
                              symbol="<unsteady>", detail=sorted(unsteady)[:8]))
    code_files = sorted(p for s_, p in changes if not side.get(p) and s_ != "D")      # what a whole-change finding concerns
    called_by, carriers = defaultdict(list), defaultdict(set)
    for ck in ev["calls"]:
        t, f = ck.split("\t")
        if f in by_unit:
            called_by[t].append(f)
            carriers[f].add(t)
    # --- what the pre-change tests leave behind, before and after ---------------------------------
    if h and not h["aborted"] and h.get("balance"):
        base_balance = ev.get("balance_full") if wide else ev.get("balance_sel")
        # The whole check has to fit the Stop hook's time limit (300 s by default, for a budget of 60).
        # The second measurement is the last thing to run and the first to be given up.
        left = budget * 4.3 - (time.time() - started) if started else budget
        if base_balance and left < 12:
            diags.append(Diag("note", afile, 1, "시간이 모자라 테스트 뒤에 남는 자원을 비교하지 못했다", symbol="<balance-time>"))
        elif base_balance:
            try:
                diags += _left_behind(root, sha, head, py, flags, base_balance, h, ev, called_by, by_unit,
                                      (afile, aline), min(budget, left * 1.4), stats,
                                      resources or policy.DEFAULT_RESOURCES, code_files)
            except Exception as e:
                diags.append(Diag("note", afile, 1, f"자원 수지 비교 중 오류: {e!r}"[:300], symbol="<balance>"))
    status_of = dict((p, s) for s, p in changes)
    # A changed conftest.py, test helper module or test data file that existed before: any pre-change
    # test may stand on it. Files the change merely adds cannot affect the pre-change tests: they are
    # not in the copy those tests run in.
    shared_changed = any(p in withhold and status_of[p] != "A" and not named_like_test(p) for _, p in changes)

    def touched(tfile, tname):
        names = edited.get(tfile, ())
        return shared_changed or status_of.get(tfile) == "D" or tname in names or integrity.ALL in names

    groups = defaultdict(list)
    for t in sorted(failing):
        tfile, tname = _test_name(t)
        kind = "pinned" if touched(tfile, tname) else "regress"
        if called_by.get(t):
            for fkey in called_by[t]:
                rec = functions[fkey]
                _raise(rec, kind)
                if len(rec["failing_tests"]) < 20:
                    rec["failing_tests"].append(t)
            u = by_unit[called_by[t][0]]
            groups[(kind, u.file, u.lineno, u.qualname)].append(t)
        else:
            groups[(kind, afile, aline, tfile)].append(t)
    for (kind, file, line, symbol), tests in groups.items():
        shown = ", ".join(t.split("::", 1)[-1] for t in tests[:3]) + (" 외" if len(tests) > 3 else "")
        if kind == "regress":
            msg = f"변경 전 테스트 {len(tests)}개가 실패한다: {shown}"
        else:
            msg = (f"변경 전 테스트 {len(tests)}개가 실패하고, 이 변경은 그 테스트(또는 테스트가 기대는 코드)도 "
                   f"고쳤다: {shown}. 의도한 동작 변경인지는 사람이 확인해야 한다")
        detail = tests[:8]
        alone = [t for t in tests if t in in_suite_only]
        if alone:
            detail = detail + [f"{len(alone)}개는 단독으로 실행하면 통과한다. 다른 테스트 뒤에 실행될 때만 실패한다"]
        if h["aborted"]:
            detail = detail + ["변경 버전에서 pytest가 테스트를 실행하지 못했다: " + " ".join(h["tail"].split())[-200:]]
        related = [loc for loc in (_test_location(root, t) for t in tests[:3]) if loc]
        # Shown at one place, about the change as a whole: path rules look at every file it concerns,
        # and where no changed function was hit the line shown is not "the line at fault".
        diags.append(Diag(kind, file, line, msg, symbol=symbol + "#tests", detail=detail, related=related,
                          at_line=symbol in {u.qualname for u in units},
                          files=sorted(set(code_files) | {t.split("::")[0] for t in tests})))

    # --- call-by-call comparison -------------------------------------------------------------
    per = behavior.compare(ev["calls"], h["calls"], set(ev["unstable"])) if h else {}
    for u in units:
        key = f"{u.file}::{u.qualname}"
        rec = functions[key]
        rec["carriers"] = len(carriers.get(key, ()))
        ran = set(h["lines"].get(key, [])) if h else set()
        if ran:
            rec["changed_lines"] = dict(executed=sorted(u.probes & ran), missed=sorted(u.probes - ran), unknown=[])

        if u.new:
            _raise(rec, "new-executed" if ran else "new-unexecuted")
            if not ran:
                diags.append(Diag("unverified", u.file, u.lineno,
                                  f"{u.qualname}: 새 함수다. 변경 전 테스트는 이 함수를 실행하지 않는다",
                                  symbol=u.qualname))
            continue
        if not rec["carriers"]:
            if ran:                      # reached only at import time or through a shared fixture
                _raise(rec, "uncomparable")
                diags.append(Diag("unverified", u.file, u.lineno,
                                  f"{u.qualname}: 실행은 됐지만 어느 테스트의 호출인지 가릴 수 없어 비교하지 못했다",
                                  symbol=u.qualname))
            else:
                _raise(rec, "no-carrier")
                diags.append(Diag("unverified", u.file, u.lineno,
                                  f"{u.qualname}: 변경 전 테스트가 이 함수를 실행하지 않는다. 동작을 비교할 수 없다",
                                  symbol=u.qualname))
            continue

        st = per.get(key, dict(compared=0, changed=0, drift=0, unstable=0, witnesses=[]))
        rec.update(compared=st["compared"], changed=st["changed"], witnesses=st["witnesses"])
        stats["compared"] += bool(st["compared"])
        silent = [w for w in st["witnesses"] if w["new_raise"] and w["test"] not in failing]
        if silent:
            w = silent[0]
            tfile, tname = _test_name(w["test"])
            kind = "pinned" if touched(tfile, tname) else "crash"
            _raise(rec, kind)
            loc = _test_location(root, w["test"])
            diags.append(Diag(kind, u.file, u.lineno,
                              f"{u.qualname}: 기준 버전에서 정상이던 입력이 예외를 낸다 (테스트는 통과한다)",
                              symbol=u.qualname + "#raise",
                              detail=[f"입력 {w['args']}", f"기준 {w['base']}", f"변경 {w['head']}",
                                      f"운반한 테스트 {w['test']}"],
                              related=[loc] if loc else []))
        if st["changed"] > len(silent):          # a crash already reported is not repeated as "changed"
            _raise(rec, "changed")
            shown = [w for w in st["witnesses"] if w not in silent][:2]
            diags.append(Diag("changed", u.file, u.lineno,
                              f"{u.qualname}: 기록된 호출 {st['compared']}개 중 {st['changed']}개에서 결과가 달라졌다",
                              symbol=u.qualname + "#changed",
                              detail=[f"입력 {w['args']}  기준 {w['base']}  변경 {w['head']}" for w in shown]))
        elif st["compared"] and not st["changed"]:
            _raise(rec, "same")
            stats["unchanged"] += 1
        elif not st["compared"]:
            _raise(rec, "uncomparable")
            diags.append(Diag("unverified", u.file, u.lineno,
                              f"{u.qualname}: 호출은 있었지만 비교하지 못했다 "
                              f"(입력이 달라진 호출 {st['drift']}, 불안정한 호출 {st['unstable']})",
                              symbol=u.qualname))
        missed = rec["changed_lines"]["missed"]
        if ran and missed:
            diags.append(Diag("unverified", u.file, missed[0],
                              f"{u.qualname}: 변경한 줄 {', '.join(map(str, missed[:6]))} 이(가) 실행되지 않았다",
                              symbol=u.qualname + "#lines"))
    return diags
