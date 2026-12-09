"""pytest plugin: watch the target functions while the existing tests run.

For every call of a target function it records the arguments and what came
out (return value, exception, or the values a generator yielded), and which
lines of the target ran. The tests are only carriers of real inputs: their own
assertions play no part here.

Config (environment):
  EVC_TRACE_TARGETS    JSON file: [{"file": "/abs/path.py", "qualname": "Class.method", "key": "rel/path.py::Class.method"}]
  EVC_TRACE_OUT        JSONL output path
  EVC_TRACE_MAX_CALLS  recorded calls per (test, function), default 25
  EVC_BALANCE          "count": after each test, how many more open files, threads, child processes and
                       memory blocks there are than before it (cheap). "detail": the same measured
                       carefully: each test runs twice and what the second run leaves is recorded
                       (garbage collected first, threads and children given a moment to end), with
                       memory in bytes and where it was allocated (tracemalloc; slow, for a few tests).
  EVC_TRACE_ROOTS      os.pathsep-separated spellings of the directory the run happens in. They are
                       replaced by "<repo>" in recorded values, so that the same code running in two
                       different copies of the repository records the same text.

Built on sys.monitoring (PEP 669, Python 3.12+). A code object that is not a
target switches its own events off the first time it is seen, so the rest of
the suite runs at nearly full speed.
"""
import gc
import json
import os
import re
import sys
import threading
import time

import pytest

TOOL = 4
MAXC = int(os.environ.get("EVC_TRACE_MAX_CALLS", "25"))
ADDR = re.compile(r" at 0x[0-9a-fA-F]+")
PLAIN = re.compile(r"^<[\w.<>]+ object at 0x[0-9a-fA-F]+>$")     # object.__repr__: says nothing about content
ROOTS = sorted((r for r in os.environ.get("EVC_TRACE_ROOTS", "").split(os.pathsep) if r), key=len, reverse=True)
GEN_FLAGS = 0x20 | 0x80 | 0x200      # generator, coroutine, async generator
BALANCE = os.environ.get("EVC_BALANCE", "")

_targets = {}     # realpath -> {co_qualname: key}
_code_key = {}    # code object -> key | None
_real = {}
_cur = "<collect>"
_open = {}        # id(frame) -> record in progress
_count = {}       # (test, key) -> calls seen
_lines = {}       # key -> executed line numbers
_buf = []
_fh = None
_active = False
_last_counts = None
_every = None     # memory is measured every this many tests (1, 8 or 64, by the size of the heap)
_seen = 0
_forced = 0       # garbage collections this plugin asked for in the cheap pass
_shared = 0       # depth of fixtures with a scope wider than one test that are being set up right now


def _r(v, lim=400, deep=True):
    try:
        s = repr(v)
        if deep and PLAIN.match(s):
            # No __repr__ of its own: show its attributes, one level, so that a change in them is visible.
            attrs = sorted(vars(v).items())[:12]
            s = f"<{type(v).__qualname__} " + ", ".join(f"{k}={_r(x, 80, False)}" for k, x in attrs) + ">"
    except BaseException as e:
        s = f"<repr failed: {type(e).__name__}>"
    s = ADDR.sub(" at 0x?", s)
    for root in ROOTS:
        s = s.replace(root, "<repo>")
    return s if len(s) <= lim else s[:lim] + f"...<{len(s)} chars>"


def _key_for(code):
    fn = code.co_filename
    rp = _real.get(fn)
    if rp is None:
        rp = _real[fn] = os.path.realpath(fn)
    names = _targets.get(rp)
    key = names.get(code.co_qualname) if names else None
    _code_key[code] = key
    if key is not None:
        _lines.setdefault(key, set())
        sys.monitoring.set_local_events(TOOL, code, sys.monitoring.events.LINE)
    return key


def _on_start(code, offset):
    key = _code_key.get(code, 0)
    if key == 0:
        key = _key_for(code)
    if key is None:
        return sys.monitoring.DISABLE
    ck = (_cur, key)
    n = _count.get(ck, 0)
    _count[ck] = n + 1
    if n >= MAXC:
        return None
    frame = sys._getframe(1)
    nargs = code.co_argcount + code.co_kwonlyargcount + bool(code.co_flags & 0x04) + bool(code.co_flags & 0x08)
    loc = frame.f_locals
    args = {name: (_r(loc[name]) if name in loc else "<unset>") for name in code.co_varnames[:nargs]}
    rec = {"t": _cur, "f": key, "i": n, "a": args, "y": []}
    if _shared:
        rec["shared"] = 1          # made on behalf of more tests than the current one
    _open[id(frame)] = rec
    return None


def _on_line(code, line):
    key = _code_key.get(code)
    if key is not None:
        _lines[key].add(line)
    return sys.monitoring.DISABLE     # each line needs reporting once


def _finish(rec, kind, val):
    rec["k"], rec["v"] = kind, val
    if not rec["y"]:
        del rec["y"]
    _buf.append(rec)


def _on_return(code, offset, retval):
    if _code_key.get(code) is None:
        return sys.monitoring.DISABLE
    rec = _open.pop(id(sys._getframe(1)), None)
    if rec is not None:
        if code.co_flags & GEN_FLAGS:
            _finish(rec, "gen-done", _r(retval) if retval is not None else None)
        else:
            _finish(rec, "return", _r(retval))
    return None


def _on_yield(code, offset, val):
    if _code_key.get(code) is None:
        return sys.monitoring.DISABLE
    rec = _open.get(id(sys._getframe(1)))
    if rec is not None and len(rec["y"]) < 40:
        rec["y"].append(_r(val, 200))
    return None


def _on_unwind(code, offset, exc):
    if not _code_key.get(code):
        return None
    rec = _open.pop(id(sys._getframe(1)), None)
    if rec is not None:
        if isinstance(exc, GeneratorExit):
            _finish(rec, "gen-closed", None)
        else:
            _finish(rec, "raise", f"{type(exc).__name__}: {str(exc)[:200]}")
    return None


def _flush():
    for fid in list(_open):
        _finish(_open.pop(fid), "open", None)
    if _fh is not None and _buf:
        _fh.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in _buf))
        _fh.flush()
    _buf.clear()


def pytest_configure(config):
    global _fh, _active
    tpath, opath = os.environ.get("EVC_TRACE_TARGETS"), os.environ.get("EVC_TRACE_OUT")
    if not tpath or not opath or hasattr(config, "workerinput"):
        return
    with open(tpath) as f:
        for t in json.load(f):
            _targets.setdefault(os.path.realpath(t["file"]), {})[t["qualname"]] = t["key"]
    _fh = open(opath, "w")
    mon, E = sys.monitoring, sys.monitoring.events
    mon.use_tool_id(TOOL, "evc-trace")
    mon.register_callback(TOOL, E.PY_START, _on_start)
    mon.register_callback(TOOL, E.PY_RETURN, _on_return)
    mon.register_callback(TOOL, E.PY_YIELD, _on_yield)
    mon.register_callback(TOOL, E.PY_UNWIND, _on_unwind)
    mon.register_callback(TOOL, E.LINE, _on_line)
    mon.set_events(TOOL, E.PY_START | E.PY_RETURN | E.PY_YIELD | E.PY_UNWIND)
    _active = True


@pytest.hookimpl(hookwrapper=True)
def pytest_fixture_setup(fixturedef, request):
    """A call made while a module/session fixture is set up serves every test that uses the fixture."""
    global _shared
    wide = fixturedef.scope != "function"
    if wide:
        _shared += 1
    try:
        yield
    finally:
        if wide:
            _shared -= 1


# --- what a test leaves behind ---------------------------------------------------------------------
def _fd_names():
    for d in ("/proc/self/fd", "/dev/fd"):
        try:
            return d, os.listdir(d)
        except OSError:
            pass
    return None, None


def _child_pids():
    """Children that are still running. One that has ended and only waits to be reaped is not counted:
    the subprocess module reaps it the next time it is used, and whether that has happened yet is a
    matter of timing, which must not decide a finding."""
    try:
        tids = os.listdir("/proc/self/task")
    except OSError:
        return None
    pids = set()
    for tid in tids:
        try:
            with open(f"/proc/self/task/{tid}/children") as f:
                found = f.read().split()
        except OSError:
            continue
        for pid in found:
            try:
                with open(f"/proc/{pid}/stat") as f:
                    state = f.read().rsplit(") ", 1)[1][:1]
            except (OSError, IndexError):
                continue
            if state not in ("Z", "X"):
                pids.add(pid)
    return pids - _pool_pids() if pids else pids


def _pool_threads():
    """Worker threads of executors. A pool starts a worker when it finds none idle and keeps it for
    later: when that happens is a matter of timing, and the thread is the pool's, not the test's."""
    mod = sys.modules.get("concurrent.futures.thread")
    try:
        return set(mod._threads_queues) if mod else set()
    except Exception:
        return set()


def _pool_pids():
    """Children that multiprocessing started and manages (pool workers, its resource tracker)."""
    pids = set()
    try:
        mod = sys.modules.get("multiprocessing.process")
        pids.update(str(p.pid) for p in (mod._children if mod else ()))
        tracker = sys.modules.get("multiprocessing.resource_tracker")
        if tracker and getattr(tracker._resource_tracker, "_pid", None):
            pids.add(str(tracker._resource_tracker._pid))
    except Exception:
        pass
    return pids


def _own_threads():
    pool = _pool_threads()
    return [t for t in threading.enumerate() if t not in pool]


def _rss_pages():
    try:
        with open("/proc/self/statm") as f:
            return int(f.read().split()[1])
    except (OSError, ValueError, IndexError):
        return None


def _blocks():
    """Memory blocks in use, or None when it is not this test's turn to be measured.

    sys.getallocatedblocks walks the whole heap: 0.3 µs with 100,000 blocks in use, 9 µs with a
    million, 50 µs with three million (calling it for every one of `packaging`'s 64,000 collected
    tests doubled the run). So with a large heap it is called once per 8 or 64 tests, and the delta
    then belongs to that group of tests.

    How often is decided by the size of the heap at the first call, not by timing that call: a
    verdict must not depend on how busy the machine was (a timed call on a loaded machine took a
    small suite for a large one and never measured its memory at all)."""
    global _every, _seen
    _seen += 1
    if _every is None:
        n = sys.getallocatedblocks()
        _every = 1 if n <= 1_500_000 else 8 if n <= 12_000_000 else 64
        return n
    return sys.getallocatedblocks() if _seen % _every == 0 else None


def _counts(memory=True):
    _, names = _fd_names()
    kids = _child_pids()
    return dict(fds=None if names is None else len(names), threads=len(_own_threads()),
                children=None if kids is None else len(kids), blocks=_blocks() if memory else None, rss=_rss_pages())


def _delta(before, after):
    return {k: after[k] - before[k] for k in before if before[k] is not None and after[k] is not None}


def _shown(text):
    for root in ROOTS:
        text = text.replace(root, "<repo>")
    return text


def _stable(name):
    """A name as it will read on every run: pytest's numbered directories, inode and thread counters
    change from run to run, and a finding a person has acknowledged must stay the same finding."""
    name = re.sub(r"pytest-\d+", "pytest-N", _shown(name))
    name = re.sub(r":\[\d+\]", "", name)                     # socket:[12345], pipe:[678]
    return re.sub(r"\b(Thread|ThreadPoolExecutor|Dummy|Process|asyncio)-\d+(_\d+)?", r"\1-N", name)


GRACE = 2.0     # seconds a thread or child process gets to end by itself before it counts as left behind


def _settle(threads0, kids0):
    deadline = time.monotonic() + GRACE
    for t in [t for t in _own_threads() if t not in threads0 and t is not threading.current_thread()]:
        try:
            t.join(max(0.0, deadline - time.monotonic()))
        except RuntimeError:
            pass
    while kids0 is not None and time.monotonic() < deadline and (_child_pids() or set()) - kids0:
        time.sleep(0.02)
    gc.collect()


def _state():
    import tracemalloc
    fd_dir, names = _fd_names()
    return dict(fd_dir=fd_dir, fds=None if names is None else set(names), threads=set(_own_threads()),
                kids=_child_pids(), mem=tracemalloc.get_traced_memory()[0])


def _between(a, b):
    """What is there at b that was not at a: (counts, names)."""
    bal, what = dict(mem=b["mem"] - a["mem"]), {}
    if a["fds"] is not None and b["fds"] is not None:
        bal["fds"] = len(b["fds"]) - len(a["fds"])
        targets = []
        for n in sorted(b["fds"] - a["fds"], key=lambda x: int(x) if x.isdigit() else 0)[:6]:
            try:
                targets.append(_stable(os.readlink(f"{b['fd_dir']}/{n}")))
            except OSError:
                pass                                      # the descriptor of the listing itself
        what["fds"] = targets
    left = [t for t in b["threads"] if t not in a["threads"]]
    bal["threads"] = len(left)
    what["threads"] = sorted(_stable(t.name) + (" (daemon)" if t.daemon else "") for t in left)[:6]
    if a["kids"] is not None and b["kids"] is not None:
        new = sorted(b["kids"] - a["kids"])
        bal["children"] = len(new)
        cmds = []
        for pid in new[:6]:
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    cmds.append(f.read().replace(b"\0", b" ").decode(errors="replace").strip() or "(이름 없는 프로세스)")
            except OSError:
                cmds.append("(이름 없는 프로세스)")
        what["children"] = sorted(cmds)
    return bal, what


def _measure_carefully(item, nextitem):
    """For the few tests the cheap count picked out. The test runs twice in this process, and what
    counts is what the SECOND run leaves: a log file, a pool or a cache table that is set up on first
    use and kept is not left behind again, a file that is opened and forgotten on every call is.
    Garbage is collected on both sides, and threads and child processes get a moment to end."""
    import tracemalloc
    from _pytest.runner import runtestprotocol
    if not tracemalloc.is_tracing():
        tracemalloc.start(1)
    gc.collect()
    a = _state()
    yield                                                 # the first run, reported as usual
    _settle(a["threads"], a["kids"])
    b = _state()
    first, _ = _between(a, b)
    snap = tracemalloc.take_snapshot() if first["mem"] >= 20_000 else None      # costly: only where memory stayed
    again = False
    try:
        reports = runtestprotocol(item, nextitem=nextitem, log=False)           # pytest re-creates the fixtures
        again = bool(reports) and all(r.passed for r in reports)
    except Exception:
        again = False
    _settle(b["threads"], b["kids"])
    c = _state()
    bal, what = _between(b, c)
    if snap is not None and bal["mem"] > 0:
        top = []
        for st in tracemalloc.take_snapshot().compare_to(snap, "lineno")[:40]:
            frame = st.traceback[0]
            if st.size_diff > 0 and any(frame.filename.startswith(r) for r in ROOTS):
                top.append(f"{_shown(frame.filename)}:{frame.lineno} +{st.size_diff}B")
                if len(top) == 3:
                    break
        what["top"] = top
    _buf.append({"t": item.nodeid, "bal": bal, "first": first, "again": again, "what": what})


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    if not (_active and BALANCE):
        yield
        return
    if BALANCE == "detail":
        yield from _measure_carefully(item, nextitem)
        return
    global _last_counts, _forced
    before = _last_counts or _counts()      # one count per test: the end of one test is the start of the next
    yield
    after = _counts()
    if before["blocks"] is None or after["blocks"] is None:
        after["blocks"], carried = None, before["blocks"]      # memory waits for the next measured test
    else:
        carried = None
    d = _delta(before, after)
    if d.get("fds", 0) > 0 or d["threads"] > 0 or d.get("children", 0) > 0:
        # Something seems left: is it garbage that only waits to be collected? A collection around every
        # test would cost far more than the tests themselves (measured on click: 5 s became 92 s), so
        # memory is not a reason to collect here. Its count stays rough, the same way on both versions,
        # and the careful second measurement sorts it out.
        _forced += 1
        gc.collect()
        again = _counts(memory=False)
        again["blocks"] = after["blocks"]
        after = again
        d = _delta(before, after)
    if carried is not None:
        after["blocks"] = carried                             # keep the last measured value as the baseline
    _last_counts = after
    if "blocks" in d:
        d["span"] = _every or 1                               # how many tests this memory delta covers
    _buf.append({"t": item.nodeid, "bal": d})


def pytest_collectreport(report):
    if _active and report.failed:
        _buf.append({"t": report.nodeid, "outcome": "failed", "when": "collect"})


def pytest_runtest_logstart(nodeid, location):
    global _cur
    _cur = nodeid


def pytest_runtest_logreport(report):
    if _active and (report.when == "call" or report.outcome != "passed"):
        _buf.append({"t": report.nodeid, "outcome": report.outcome, "when": report.when})


def pytest_runtest_logfinish(nodeid, location):
    global _cur
    if _active:
        _flush()
    _cur = "<between>"


def pytest_unconfigure(config):
    global _active, _fh
    if _active:
        sys.monitoring.set_events(TOOL, 0)
        sys.monitoring.free_tool_id(TOOL)
        _buf.append({"lines": {k: sorted(v) for k, v in _lines.items()}, "forced_gc": _forced})
        _flush()
        _fh.close()
        _fh, _active = None, False
