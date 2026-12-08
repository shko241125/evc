"""pytest plugin: record what the target functions were called with and what came out.

This is the "carrier + effect capture" half of the base-version oracle (spike S1).
Existing tests carry real inputs into the changed functions; we only watch.

Config (environment):
  EVC_TRACE_TARGETS  JSON file: [{"file": "/abs/path.py", "qualname": "Class.method", "key": "rel/path.py::Class.method"}]
  EVC_TRACE_OUT      JSONL output path
  EVC_TRACE_MAX_CALLS  recorded calls per (test, function), default 25

Uses sys.monitoring (PEP 669, Python 3.12+): non-target code objects disable
their own events on first hit, so the overhead outside the targets is near zero.
"""
import json
import os
import re
import sys

TOOL = 4  # free tool id (0 debugger, 1 coverage, 2 profiler, 5 optimizer are reserved by convention)
MAXC = int(os.environ.get("EVC_TRACE_MAX_CALLS", "25"))
ADDR = re.compile(r" at 0x[0-9a-fA-F]+")
GEN_FLAGS = 0x20 | 0x80 | 0x200  # generator, coroutine, async generator

_targets = {}     # realpath -> {co_qualname: key}
_code_key = {}    # code object -> key | None
_real = {}        # co_filename -> realpath
_cur = "<collect>"
_open = {}        # id(frame) -> record
_count = {}       # (test, key) -> calls seen
_buf = []
_fh = None
_active = False


def _r(v, lim=400):
    try:
        s = repr(v)
    except BaseException as e:  # repr of arbitrary objects can do anything
        s = f"<repr failed: {type(e).__name__}>"
    s = ADDR.sub(" at 0x?", s)
    return s if len(s) <= lim else s[:lim] + f"...<{len(s)} chars>"


def _key_for(code):
    fn = code.co_filename
    rp = _real.get(fn)
    if rp is None:
        rp = _real[fn] = os.path.realpath(fn)
    names = _targets.get(rp)
    key = names.get(code.co_qualname) if names else None
    _code_key[code] = key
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
    nargs = code.co_argcount + code.co_kwonlyargcount
    if code.co_flags & 0x04:
        nargs += 1
    if code.co_flags & 0x08:
        nargs += 1
    loc = frame.f_locals
    args = {}
    for name in code.co_varnames[:nargs]:
        args[name] = _r(loc[name]) if name in loc else "<unset>"
    _open[id(frame)] = {"t": _cur, "f": key, "i": n, "a": args, "y": []}
    return None


def _finish(rec, kind, val):
    rec["k"] = kind
    rec["v"] = val
    if not rec["y"]:
        del rec["y"]
    _buf.append(rec)


def _on_return(code, offset, retval):
    key = _code_key.get(code)
    if key is None:
        return sys.monitoring.DISABLE
    rec = _open.pop(id(sys._getframe(1)), None)
    if rec is not None:
        if code.co_flags & GEN_FLAGS:
            _finish(rec, "gen-done", _r(retval) if retval is not None else None)
        else:
            _finish(rec, "return", _r(retval))
    return None


def _on_yield(code, offset, val):
    key = _code_key.get(code)
    if key is None:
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


def _flush(final_kind="open"):
    for fid in list(_open):
        _finish(_open.pop(fid), final_kind, None)
    if _fh is not None and _buf:
        _fh.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in _buf))
        _fh.flush()
    _buf.clear()


def pytest_configure(config):
    global _fh, _active
    tpath = os.environ.get("EVC_TRACE_TARGETS")
    opath = os.environ.get("EVC_TRACE_OUT")
    if not tpath or not opath or hasattr(config, "workerinput"):
        return
    with open(tpath) as f:
        for t in json.load(f):
            _targets.setdefault(os.path.realpath(t["file"]), {})[t["qualname"]] = t["key"]
    _fh = open(opath, "w")
    mon = sys.monitoring
    mon.use_tool_id(TOOL, "evc-trace")
    E = mon.events
    mon.register_callback(TOOL, E.PY_START, _on_start)
    mon.register_callback(TOOL, E.PY_RETURN, _on_return)
    mon.register_callback(TOOL, E.PY_YIELD, _on_yield)
    mon.register_callback(TOOL, E.PY_UNWIND, _on_unwind)
    mon.set_events(TOOL, E.PY_START | E.PY_RETURN | E.PY_YIELD | E.PY_UNWIND)
    _active = True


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
        _flush()
        _fh.close()
        _fh = None
        _active = False
