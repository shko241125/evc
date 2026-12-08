"""pytest plugin: watch the target functions while the existing tests run.

For every call of a target function it records the arguments and what came
out (return value, exception, or the values a generator yielded), and which
lines of the target ran. The tests are only carriers of real inputs: their own
assertions play no part here.

Config (environment):
  EVC_TRACE_TARGETS    JSON file: [{"file": "/abs/path.py", "qualname": "Class.method", "key": "rel/path.py::Class.method"}]
  EVC_TRACE_OUT        JSONL output path
  EVC_TRACE_MAX_CALLS  recorded calls per (test, function), default 25
  EVC_TRACE_ROOTS      os.pathsep-separated spellings of the directory the run happens in. They are
                       replaced by "<repo>" in recorded values, so that the same code running in two
                       different copies of the repository records the same text.

Built on sys.monitoring (PEP 669, Python 3.12+). A code object that is not a
target switches its own events off the first time it is seen, so the rest of
the suite runs at nearly full speed.
"""
import json
import os
import re
import sys

import pytest

TOOL = 4
MAXC = int(os.environ.get("EVC_TRACE_MAX_CALLS", "25"))
ADDR = re.compile(r" at 0x[0-9a-fA-F]+")
PLAIN = re.compile(r"^<[\w.<>]+ object at 0x[0-9a-fA-F]+>$")     # object.__repr__: says nothing about content
ROOTS = sorted((r for r in os.environ.get("EVC_TRACE_ROOTS", "").split(os.pathsep) if r), key=len, reverse=True)
GEN_FLAGS = 0x20 | 0x80 | 0x200      # generator, coroutine, async generator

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
        _buf.append({"lines": {k: sorted(v) for k, v in _lines.items()}})
        _flush()
        _fh.close()
        _fh, _active = None, False
