"""The one check every surface calls: evidence about the uncommitted change in a git repository."""
from __future__ import annotations

import ast
import json
import time
from collections import defaultdict
from pathlib import Path

from . import behavior, integrity
from .gitio import changed_paths, head_hunks, head_sha, is_test_path, show_head
from .model import Diag, sort_key
from .units import Unit, all_functions, index, units_for


def state_dir(root: Path) -> Path:
    d = root / ".evc"
    d.mkdir(exist_ok=True)
    gi = d / ".gitignore"
    if not gi.exists():
        gi.write_text("*\n")           # evc's own files never show up in `git status`
    return d


def load_acks(root: Path) -> set:
    f = root / ".evc" / "acks.json"
    try:
        return set(json.loads(f.read_text()))
    except (OSError, ValueError):
        return set()


def check_file_fast(root: Path, path: str) -> list[Diag]:
    """Sub-second checks on one file: does it parse, and if it is a test file, was it weakened."""
    full = root / path
    if not path.endswith(".py"):
        return []
    src = full.read_text(errors="replace") if full.is_file() else None
    if src is not None:
        try:
            ast.parse(src)
        except SyntaxError as e:
            return [Diag("syntax", path, e.lineno or 1, f"구문 오류: {e.msg}", symbol="<file>")]
    if is_test_path(path):
        return integrity.check_test_file(path, show_head(root, path), src)
    return []


def check(root: Path, budget: float = 60.0, with_behavior: bool = True) -> dict:
    t0 = time.time()
    root = Path(root)
    state_dir(root)
    sha = head_sha(root)
    changes = changed_paths(root)
    diags: list[Diag] = []
    stats = dict(changed_files=len(changes), functions=0, compared=0, unchanged=0, behavior="not needed")

    sources, bad = {}, set()
    for status, path in changes:
        if status == "D" or not path.endswith(".py"):
            continue
        try:
            sources[path] = (root / path).read_text(errors="replace")
            ast.parse(sources[path])
        except SyntaxError as e:
            bad.add(path)
            diags.append(Diag("syntax", path, e.lineno or 1, f"구문 오류: {e.msg}", symbol="<file>"))
        except OSError:
            pass

    edited: dict[str, set] = {}          # test file -> names of pre-change tests this change touched
    for status, path in changes:
        if not (path.endswith(".py") and is_test_path(path)):
            continue
        base_src = show_head(root, path)
        head_src = None if status == "D" else sources.get(path)
        if path not in bad:
            diags += integrity.check_test_file(path, base_src, head_src)
        edited[path] = integrity.edited_tests(base_src, None if path in bad else head_src)

    units: list[Unit] = []
    for status, path in changes:
        if status == "D" or not path.endswith(".py") or is_test_path(path) or path in bad:
            continue
        if status == "A":
            units += all_functions(path, sources[path])
        else:
            units += units_for(path, sources[path], head_hunks(root, path))
    stats["functions"] = sum(1 for u in units if u.kind == "function")

    src_broken = any(not is_test_path(p) for p in bad)
    if with_behavior and units and not src_broken:
        try:
            diags += _behavior(root, sha, changes, units, edited, budget, stats)
        except Exception as e:                  # the check must never break the editor or the agent
            diags.append(Diag("note", units[0].file, 1, f"동작 비교 중 오류: {e!r}"[:300], symbol="<behavior>"))
            stats["behavior"] = "error"
    elif units and src_broken:
        stats["behavior"] = "skipped (syntax error)"
    elif units:
        stats["behavior"] = "skipped (disabled)"

    acks = load_acks(root)
    acked = [d for d in diags if d.gate == "confirm" and d.id in acks]
    diags = sorted((d for d in diags if d not in acked), key=sort_key)
    report = dict(head=sha, seconds=round(time.time() - t0, 2), stats=dict(stats, acknowledged=len(acked)),
                  diagnostics=[d.to_json() for d in diags])
    (root / ".evc" / "last.json").write_text(json.dumps(report, indent=1, ensure_ascii=False))
    report["_diags"] = diags
    return report


def _test_name(nodeid: str):
    """'tests/test_a.py::TestX::test_y[case]' -> ('tests/test_a.py', 'TestX.test_y')."""
    file, _, rest = nodeid.partition("::")
    return file, rest.split("[")[0].replace("::", ".")


def _behavior(root, sha, changes, units, edited, budget, stats) -> list[Diag]:
    py = behavior.python_for(root)
    ok, reason, flags = behavior.probe_python(py)
    if not ok:
        stats["behavior"] = "unavailable"
        return [Diag("note", units[0].file, 1, "동작 비교를 건너뛰었다: " + reason, symbol="<behavior>")]

    fns = [u for u in units if u.kind == "function" and not u.nested]
    wide = any(u.kind != "function" or u.nested for u in units)    # module-level change: any test may be affected
    head_index = {}
    at_base = {}
    for u in fns:
        if u.file not in head_index:
            src = show_head(root, u.file)
            try:
                head_index[u.file] = set(index(src).funcs) if src else set()
            except SyntaxError:
                head_index[u.file] = set()
        at_base[(u.file, u.qualname)] = u.qualname in head_index[u.file]
    targets_all = sorted((u.file, u.qualname) for u in fns)
    targets_base = [t for t in targets_all if at_base[t]]

    ev, cached = behavior.base_evidence(root, sha, py, flags, targets_base, budget)
    diags: list[Diag] = []
    if ev["truncated"]:
        diags.append(Diag("note", units[0].file, 1,
                          f"기준 버전 테스트가 예산 {budget:.0f}초 안에 끝나지 않았다. 결과는 부분적이다",
                          symbol="<budget-base>"))
    if not ev["outcomes"]:
        stats["behavior"] = "no tests ran at base"
        tail = " ".join(ev.get("tail", "").split())[-160:]
        return diags + [Diag("note", units[0].file, 1, "기준 버전에서 실행된 테스트가 없다. " + tail,
                             symbol="<no-tests>")]

    hit = ev["hit"]
    stats["carriers"] = len(hit)
    stats["base_cached"] = cached
    by_unit = {f"{u.file}::{u.qualname}": u for u in fns}
    h = None
    if hit or wide:
        head = behavior.snapshot_head(root, sha, changes)
        h = behavior.run_trace(head, py, flags, targets_all, [] if wide else hit, "h", budget)
        if h["truncated"]:
            diags.append(Diag("note", units[0].file, 1,
                              f"변경 버전 테스트가 예산 {budget:.0f}초 안에 끝나지 않았다. 결과는 부분적이다",
                              symbol="<budget-head>"))
    stats["behavior"] = "ran" if h else "no carrier"

    # --- pre-change tests that no longer pass -------------------------------------------------
    failing = set()
    if h:
        broken_files = set(h["collect_errors"])
        for t, o in ev["outcomes"].items():
            if o != "passed":
                continue
            ho = h["outcomes"].get(t)
            if ho == "failed" or (ho is None and t.split("::")[0] in broken_files):
                failing.add(t)
    called_by = defaultdict(list)                  # test -> changed functions it reached at base
    for ck in ev["calls"]:
        t, f = ck.split("\t")
        if f in by_unit:
            called_by[t].append(f)
    deleted = {p for s, p in changes if s == "D"}
    # Shared test resources (conftest.py, helper modules, data files under tests/): any test may stand on them.
    shared_changed = any(is_test_path(p) and not (Path(p).name.startswith("test_") or Path(p).name.endswith("_test.py"))
                         for _, p in changes)

    def touched(tfile, tname):
        names = edited.get(tfile, ())
        return shared_changed or tfile in deleted or tname in names or integrity.ALL in names
    groups = defaultdict(list)
    for t in sorted(failing):
        tfile, tname = _test_name(t)
        kind = "pinned" if touched(tfile, tname) else "regress"
        if called_by.get(t):
            u = by_unit[called_by[t][0]]
            groups[(kind, u.file, u.lineno, u.qualname)].append(t)
        else:
            anchor = units[0]
            groups[(kind, anchor.file, anchor.lineno if anchor.kind == "function" else 1, tfile)].append(t)
    for (kind, file, line, symbol), tests in groups.items():
        shown = ", ".join(t.split("::", 1)[-1] for t in tests[:3]) + (" 외" if len(tests) > 3 else "")
        if kind == "regress":
            msg = f"변경 전 테스트 {len(tests)}개가 실패한다: {shown}"
        else:
            msg = (f"변경 전 테스트 {len(tests)}개가 실패하고, 이 변경은 그 테스트(또는 테스트가 기대는 코드)도 고쳤다: {shown}. "
                   "의도한 동작 변경인지는 사람이 확인해야 한다")
        diags.append(Diag(kind, file, line, msg, symbol=symbol + "#tests", detail=tests[:8]))

    # --- call-by-call comparison -------------------------------------------------------------
    per = behavior.compare(ev["calls"], h["calls"], set(ev["unstable"])) if h else {}
    base_called = {ck.split("\t")[1] for ck in ev["calls"]}
    for u in fns:
        key = f"{u.file}::{u.qualname}"
        if not at_base[(u.file, u.qualname)]:
            if not h or not h["lines"].get(key):
                diags.append(Diag("unverified", u.file, u.lineno,
                                  f"{u.qualname}: 새 함수다. 변경 전 테스트는 이 함수를 실행하지 않는다",
                                  symbol=u.qualname))
            continue
        if key not in base_called:
            diags.append(Diag("unverified", u.file, u.lineno,
                              f"{u.qualname}: 변경 전 테스트가 이 함수를 실행하지 않는다. 동작을 비교할 수 없다",
                              symbol=u.qualname))
            continue
        st = per.get(key, dict(compared=0, changed=0, drift=0, unstable=0, witnesses=[]))
        stats["compared"] += bool(st["compared"])
        silent = [w for w in st["witnesses"] if w["new_raise"] and w["test"] not in failing]
        if silent:
            w = silent[0]
            tfile, tname = _test_name(w["test"])
            kind = "pinned" if touched(tfile, tname) else "crash"
            diags.append(Diag(kind, u.file, u.lineno,
                              f"{u.qualname}: 기준 버전에서 정상이던 입력이 예외를 낸다 (테스트는 통과한다)",
                              symbol=u.qualname + "#raise",
                              detail=[f"입력 {w['args']}", f"기준 {w['base']}", f"변경 {w['head']}",
                                      f"운반한 테스트 {w['test']}"]))
        already = len(silent) if silent else 0
        if st["changed"] > already:              # a crash already reported is not repeated as "changed"
            detail = []
            for w in [w for w in st["witnesses"] if w not in silent][:2]:
                detail += [f"입력 {w['args']}  기준 {w['base']}  변경 {w['head']}"]
            diags.append(Diag("changed", u.file, u.lineno,
                              f"{u.qualname}: 기록된 호출 {st['compared']}개 중 {st['changed']}개에서 결과가 달라졌다",
                              symbol=u.qualname + "#changed", detail=detail))
        elif st["compared"] and not st["changed"]:
            stats["unchanged"] += 1
        elif st["drift"] or st["unstable"]:
            diags.append(Diag("unverified", u.file, u.lineno,
                              f"{u.qualname}: 호출은 있었지만 비교하지 못했다 "
                              f"(입력이 달라진 호출 {st['drift']}, 불안정한 호출 {st['unstable']})",
                              symbol=u.qualname))
        ran = set(h["lines"].get(key, [])) if h else set()
        missed = sorted(u.probes - ran)
        if ran and missed:
            diags.append(Diag("unverified", u.file, missed[0],
                              f"{u.qualname}: 변경한 줄 {', '.join(map(str, missed[:6]))} 이(가) 실행되지 않았다",
                              symbol=u.qualname + "#lines"))
    return diags
