"""The base-version oracle: run the pre-change tests against HEAD and against the working copy, compare.

Nothing here touches the user's working tree. Under .evc/cache/<HEAD>/ there are
    base/       `git archive HEAD`. Never executed in, so it stays what HEAD is.
    base-run/   a copy of base/ in which the pre-change tests run against HEAD's code
    head/       a copy of base/ with the uncommitted source changes laid over it
The copies are real copies, not hard links: tests write files, and a shared inode would let a
test run in one copy rewrite the other.

The "head" run uses the tests exactly as they were before the change. A change cannot make
itself look good by editing its own tests.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import subprocess
import time
from collections import defaultdict
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent / "plugin"
MAX_CARRIERS = 2000         # above this many selected tests, run the whole suite instead
CACHE_VERSION = 4
_children: set = set()      # process groups of test runs in flight


def kill_children():
    """Called when the check itself is cancelled (an editor superseding it, Ctrl-C)."""
    for pid in list(_children):
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def python_for(root: Path) -> str:
    """The interpreter that can run the project's tests."""
    if os.environ.get("EVC_PYTHON"):
        return os.environ["EVC_PYTHON"]
    for cand in (".venv/bin/python", "venv/bin/python", ".venv/Scripts/python.exe"):
        if (root / cand).exists():
            return str(root / cand)
    return shutil.which("python3") or "python3"


def probe_python(py: str):
    """(ok, reason, pytest flags that neutralise plugins which break tracing)."""
    code = ("import sys, importlib.metadata as m\n"
            "import pytest\n"
            "names = {(d.metadata['Name'] or '').lower().replace('_', '-') for d in m.distributions()}\n"
            "print(int(sys.version_info >= (3, 12)), ' '.join(sorted(names & {'pytest-xdist', 'pytest-cov', 'pytest-randomly'})))\n")
    try:
        p = subprocess.run([py, "-c", code], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"{py} 를 실행할 수 없다 ({e.__class__.__name__})", []
    if p.returncode != 0:
        return False, f"{py} 에 pytest 가 없다. EVC_PYTHON 으로 프로젝트의 인터프리터를 지정한다", []
    parts = p.stdout.split()
    if parts[0] != "1":
        return False, "동작 비교에는 Python 3.12 이상이 필요하다 (sys.monitoring)", []
    flags = ["-p", "no:cacheprovider"]
    if "pytest-cov" in parts:
        flags.append("--no-cov")
    if "pytest-xdist" in parts:
        flags += ["-n", "0"]
    if "pytest-randomly" in parts:
        flags += ["-p", "no:randomly"]
    return True, "", flags


def cache_dir(root: Path, sha: str) -> Path:
    return root / ".evc" / "cache" / sha[:12]


GENERATED_SUFFIXES = (".py", ".pyi", ".so", ".pyd", ".go", ".ts", ".tsx", ".js", ".mjs", ".cjs")


def generated_files(root: Path, limit: int = 200) -> list[str]:
    """Git-ignored code files that sit inside tracked directories: a version module the build
    backend writes (setuptools-scm, hatch-vcs), an extension module compiled in place. HEAD does not
    contain them, the package does not import without them, so the snapshots borrow them from the
    working tree. Wholly ignored directories (.venv, build, __pycache__) are not touched."""
    r = subprocess.run(["git", "--no-optional-locks", "-C", str(root), "ls-files", "-z", "--others", "--ignored",
                        "--exclude-standard", "--directory"], capture_output=True, text=True, errors="replace")
    out = []
    for rel in r.stdout.split("\0"):
        if not rel or rel.endswith("/") or rel.startswith(".evc/") or not rel.endswith(GENERATED_SUFFIXES):
            continue
        f = root / rel
        if f.is_file() and not f.is_symlink() and f.stat().st_size <= 5_000_000:
            out.append(rel)
            if len(out) >= limit:
                break
    return out


def snapshot_base(root: Path, sha: str) -> Path:
    d = cache_dir(root, sha) / "base"
    if not d.exists():
        tmp = d.with_name("base.tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        ar = subprocess.Popen(["git", "-C", str(root), "archive", "--format=tar", sha], stdout=subprocess.PIPE)
        subprocess.run(["tar", "-x", "-C", str(tmp)], stdin=ar.stdout, check=True)
        ar.wait()
        for rel in generated_files(root):
            if not (tmp / rel).exists():
                (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(root / rel, tmp / rel)
        tmp.rename(d)
        for old in (root / ".evc" / "cache").iterdir():       # a new HEAD: earlier snapshots are of no use
            if old.is_dir() and old.name != sha[:12]:
                shutil.rmtree(old, ignore_errors=True)
    return d


def _fresh_copy(src: Path, dst: Path) -> Path:
    shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(src, dst, symlinks=True)
    return dst


def _sweep(pid: int):
    """A test run may leave processes behind (that is one of the things evc looks for). They were
    started in the run's own process group; do not let them outlive the check."""
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def run_cmd(cmd, cwd: Path, budget: float, env: dict | None = None) -> dict:
    """Run a tool with a time limit, in its own process group so that nothing outlives a cancelled check."""
    t0 = time.time()
    p = subprocess.Popen(cmd, cwd=cwd, env={**os.environ, **(env or {})}, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, errors="replace", start_new_session=True)
    _children.add(p.pid)
    truncated, out = False, ""
    try:
        out, _ = p.communicate(timeout=max(2.0, budget))
    except subprocess.TimeoutExpired:
        truncated = True
        for sig, wait in ((signal.SIGINT, 5), (signal.SIGKILL, None)):
            try:
                os.killpg(p.pid, sig)
                out, _ = p.communicate(timeout=wait)
                break
            except (subprocess.TimeoutExpired, ProcessLookupError):
                out = ""
    _sweep(p.pid)
    _children.discard(p.pid)
    return dict(out=out or "", rc=p.returncode, truncated=truncated, s=round(time.time() - t0, 2))


def snapshot_head(root: Path, sha: str, changes, withhold, name: str = "head") -> Path:
    """HEAD plus the uncommitted changes, except the paths in `withhold` (the test side of the change)."""
    d = _fresh_copy(snapshot_base(root, sha), cache_dir(root, sha) / name)
    for status, path in changes:
        if path in withhold:
            continue
        dst, src = d / path, root / path
        if dst.exists() or dst.is_symlink():
            dst.unlink()
        if status != "D" and src.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    return d


def run_trace(snap: Path, py: str, flags, targets, tests, tag: str, budget: float, balance: str = "count"):
    """One traced pytest run inside a snapshot. targets: [(relative file, co_qualname)].
    balance: how the run accounts for what each test leaves behind ("count", "detail" or "")."""
    work = snap.parent
    tfile, ofile = work / f"{tag}.targets.json", work / f"{tag}.jsonl"
    tfile.write_text(json.dumps([dict(file=str((snap / f).resolve()), qualname=q, key=f"{f}::{q}")
                                 for f, q in targets]))
    ofile.unlink(missing_ok=True)
    env = dict(os.environ)
    paths = [str(PLUGIN_DIR)] + [str(snap / c) for c in ("src", ".") if (snap / c).is_dir()]
    env.update(PYTHONPATH=os.pathsep.join(paths), PYTHONDONTWRITEBYTECODE="1", PYTHONHASHSEED="0",
               EVC_TRACE_TARGETS=str(tfile), EVC_TRACE_OUT=str(ofile), EVC_BALANCE=balance,
               EVC_TRACE_ROOTS=os.pathsep.join(sorted({str(snap), str(snap.resolve())})))
    # --rootdir pins what test ids are relative to. Without it pytest derives the root from its
    # arguments, a full run says "tests/test_a.py::t", a run of selected tests says "test_a.py::t",
    # and the two recordings cannot be matched.
    # --continue-on-collection-errors: one test file that fails to import must not hide all others.
    cmd = [py, "-m", "pytest", "-q", f"--rootdir={snap}", "--continue-on-collection-errors",
           "-p", "evc_trace", *flags, *tests]
    t0 = time.time()
    p = subprocess.Popen(cmd, cwd=snap, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, errors="replace", start_new_session=True)
    _children.add(p.pid)
    truncated, out = False, ""
    try:
        out, _ = p.communicate(timeout=max(2.0, budget))
    except subprocess.TimeoutExpired:
        truncated = True
        for sig, wait in ((signal.SIGINT, 10), (signal.SIGKILL, None)):
            try:
                os.killpg(p.pid, sig)
                out, _ = p.communicate(timeout=wait)
                break
            except (subprocess.TimeoutExpired, ProcessLookupError):
                out = ""
    _sweep(p.pid)
    _children.discard(p.pid)
    calls, outcomes, lines, collect_errors, wide = defaultdict(list), {}, {}, [], False
    left, what, forced = {}, {}, 0
    if ofile.exists():
        for line in ofile.read_text().splitlines():
            r = json.loads(line)
            if "lines" in r:
                lines, forced = r["lines"], r.get("forced_gc", 0)
            elif "bal" in r:
                left[r["t"]] = dict(r["bal"], **({"again": r["again"]} if "again" in r else {}))
                if r.get("what"):
                    what[r["t"]] = r["what"]
            elif r.get("when") == "collect":
                collect_errors.append(r["t"])
            elif "outcome" in r:
                if r["outcome"] != "passed" or r["t"] not in outcomes:
                    outcomes[r["t"]] = r["outcome"]
            else:
                # A call made at import time, or while a module/session fixture is set up, serves
                # tests we cannot name: selecting tests by "who called it" is then not safe.
                if "::" not in r["t"] or r.get("shared"):
                    wide = True
                calls[f"{r['t']}\t{r['f']}"].append(r)
    for v in calls.values():
        v.sort(key=lambda r: r["i"])
    # pytest exit codes: 0 all passed, 1 some failed, 5 nothing collected. 2, 3, 4 (interrupted,
    # internal error, usage error) or no report at all mean the run did not do its job.
    aborted = (not truncated) and (p.returncode not in (0, 1, 5) or (not outcomes and p.returncode != 5))
    return dict(calls=dict(calls), outcomes=outcomes, lines=lines, collect_errors=collect_errors, wide=wide,
                rc=p.returncode, aborted=aborted, s=round(time.time() - t0, 2), truncated=truncated,
                balance=left, what=what, forced_gc=forced,
                tail=(out or "")[-600:])


def confirm_failures(root: Path, sha: str, head: Path, py: str, flags, failing, budget: float,
                     selection, first_run_s):
    """Do the failures of pre-change tests hold up without the recorder? Returns (cleared, in_suite_only).

    1. The failing tests alone, on both versions, with nothing recorded. A test that passes on the
       changed code now, or fails on the unchanged code too, is cleared.
    2. Those that pass alone on both versions: the first run's selection again on the changed code,
       with nothing recorded, if that fits the budget. A test that fails again fails because of what
       runs before it, and that is the change's doing: it is not cleared (in_suite_only).

    What is cleared changed its result with the order of tests, with timing, with a leftover thread,
    or because recording arguments (repr) touched the program. None of that is evidence against the
    change, so none of it may block."""
    sel = sorted(failing) if len(failing) <= 300 else sorted({t.split("::")[0] for t in failing})
    hc = run_trace(head, py, flags, [], sel, "hc", budget)
    run = _fresh_copy(snapshot_base(root, sha), cache_dir(root, sha) / "base-run")
    bc = run_trace(run, py, flags, [], sel, "bc", budget)
    shutil.rmtree(run, ignore_errors=True)
    passes_alone = {t for t in failing if hc["outcomes"].get(t) == "passed" and bc["outcomes"].get(t) != "failed"}
    cleared = passes_alone | {t for t in failing if bc["outcomes"].get(t) == "failed"}
    in_suite_only = set()
    if passes_alone and first_run_s is not None and first_run_s <= budget:
        hs = run_trace(head, py, flags, [], selection, "hs", budget)
        if not hs["truncated"] and not hs["aborted"]:
            in_suite_only = {t for t in passes_alone if hs["outcomes"].get(t) == "failed"}
    return cleared - in_suite_only, in_suite_only


def confirm_balance(root: Path, sha: str, head: Path, py: str, flags, tests, budget: float):
    """The tests that seemed to leave more behind after the change, alone and measured carefully, on
    both versions. Returns (what was left on the changed code, what exactly, what was left on HEAD,
    whether a run was cut off). A test that did not pass in such a run says nothing and is left out."""
    hb = run_trace(head, py, flags, [], sorted(tests), "hb", budget, balance="detail")
    run = _fresh_copy(snapshot_base(root, sha), cache_dir(root, sha) / "base-run")
    bb = run_trace(run, py, flags, [], sorted(tests), "bb", budget, balance="detail")
    shutil.rmtree(run, ignore_errors=True)

    def passed(r):
        return {t: v for t, v in r["balance"].items() if r["outcomes"].get(t) == "passed" and v.get("again", True)}

    return passed(hb), hb["what"], passed(bb), hb["truncated"] or bb["truncated"]


def _out(r):
    return (r.get("k"), r.get("v"), tuple(r.get("y", ())))


def fmt(r):
    k = r.get("k")
    if k == "return":
        return r.get("v")
    if k == "raise":
        return "raises " + str(r.get("v"))
    return f"{k} yields={list(r.get('y', []))[:8]}"


def unstable_calls(c1, c2):
    """Calls recorded differently by two runs of the same base: useless as evidence, so masked."""
    bad = set()
    for ck in set(c1) | set(c2):
        x, y = c1.get(ck, []), c2.get(ck, [])
        for i in range(max(len(x), len(y))):
            if i >= len(x) or i >= len(y) or x[i]["a"] != y[i]["a"] or _out(x[i]) != _out(y[i]):
                bad.add(f"{ck}\t{i}")
    return bad


def compare(base_calls, head_calls, unstable):
    """Call-by-call comparison. Returns {function key: stats with witnesses}."""
    per = defaultdict(lambda: dict(compared=0, changed=0, drift=0, unstable=0, witnesses=[]))
    for ck, bcalls in base_calls.items():
        test, func = ck.split("\t")
        st = per[func]
        hcalls = head_calls.get(ck, [])
        for i, b in enumerate(bcalls):
            if f"{ck}\t{i}" in unstable:
                st["unstable"] += 1
                continue
            if i >= len(hcalls):
                st["drift"] += 1
                continue
            h = hcalls[i]
            common = b["a"].keys() & h["a"].keys()          # tolerate a changed signature
            if any(b["a"][k] != h["a"][k] for k in common):
                st["drift"] += len(bcalls) - i               # an upstream change reached this call
                break
            st["compared"] += 1
            if _out(b) != _out(h):
                st["changed"] += 1
                new_raise = h.get("k") == "raise" and b.get("k") != "raise"
                if len(st["witnesses"]) < 6:
                    st["witnesses"].append(dict(test=test, args=b["a"], base=fmt(b), head=fmt(h),
                                                new_raise=new_raise))
    return dict(per)


def base_evidence(root: Path, sha: str, py: str, flags, targets, budget: float):
    """Traced runs of the pre-change tests on HEAD's code, cached.

    The cache key is (HEAD, changed functions, interpreter). A cached result is not reused if it
    was cut off by a smaller budget than the one asked for now, and a run in which no test
    reported anything (a broken environment) is never cached.
    """
    key = hashlib.sha1(json.dumps([CACHE_VERSION, sorted(targets), os.path.realpath(py)]).encode()).hexdigest()[:12]
    cfile = cache_dir(root, sha) / f"base-{key}.json"
    if cfile.exists():
        ev = json.loads(cfile.read_text())
        if not (ev["truncated"] and budget > ev.get("budget", 0)):
            return ev, True
    run = _fresh_copy(snapshot_base(root, sha), cache_dir(root, sha) / "base-run")
    b1 = run_trace(run, py, flags, targets, [], "b1", budget)
    hit = sorted({ck.split("\t")[0] for ck in b1["calls"] if "::" in ck.split("\t")[0]})
    wide = b1["wide"] or len(hit) > MAX_CARRIERS
    hitset = set(hit)
    calls = {ck: v for ck, v in b1["calls"].items() if ck.split("\t")[0] in hitset}
    unstable, outcomes, truncated, notes = [], dict(b1["outcomes"]), b1["truncated"], []
    balance_sel = None
    if hit and not wide:
        run = _fresh_copy(snapshot_base(root, sha), run)     # the first run may have written files
        b2 = run_trace(run, py, flags, targets, hit, "b2", budget)
        truncated = truncated or b2["truncated"]
        balance_sel = b2["balance"]
        if b2["aborted"]:
            notes.append("기준 버전의 두 번째 실행이 중단됐다. 실행마다 달라지는 호출을 가려내지 못했다")
        else:
            calls2 = {ck: v for ck, v in b2["calls"].items() if ck.split("\t")[0] in b2["outcomes"]}
            seen = {ck: v for ck, v in calls.items() if ck.split("\t")[0] in b2["outcomes"]}
            unstable = sorted(unstable_calls(seen, calls2))
            for t in hit:                                   # a test that flips between runs proves nothing
                if t in b2["outcomes"] and b2["outcomes"][t] != outcomes.get(t):
                    outcomes[t] = "flaky"
    shutil.rmtree(run, ignore_errors=True)
    ev = dict(calls=calls, outcomes=outcomes, hit=hit, wide=wide, unstable=unstable, truncated=truncated,
              budget=budget, collect_errors=b1["collect_errors"], s=b1["s"], notes=notes,
              # what each test left behind: in the full run, and in the run of the selected tests alone.
              # The changed run is compared with the one of the same shape.
              balance_full=b1["balance"], balance_sel=balance_sel,
              tail=b1["tail"] if not b1["outcomes"] else "")
    if outcomes:
        cfile.write_text(json.dumps(ev))
    return ev, False
