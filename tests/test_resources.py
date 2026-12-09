"""What pre-change tests leave behind, before and after a change: kinds `leak` and `growth`."""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evc import engine  # noqa: E402

STORE = '''import subprocess
import threading
import time

_cache = {}
_kept = []


def read_config(path):
    with open(path) as f:
        return f.read()


def remember(key, value):
    _cache[key] = value
    return len(_cache)


def ping():
    p = subprocess.Popen(["sleep", "30"])          # a helper that must be stopped when the work is done
    p.terminate()
    p.wait()
    return 0


def tick():
    t = threading.Thread(target=time.sleep, args=(0.01,))
    t.start()
    t.join()
    return True
'''
TEST_STORE = '''import store


def test_read(tmp_path):
    p = tmp_path / "c.txt"
    p.write_text("x")
    for _ in range(5):
        assert store.read_config(p) == "x"


def test_remember():
    for i in range(1000):
        store.remember(i % 10, str(i) * 100)        # distinct values: what stays is well above the threshold


def test_ping():
    assert store.ping() == 0


def test_tick():
    assert store.tick()
'''
KEEPS_FILES = ("    with open(path) as f:\n        return f.read()", "    f = open(path)\n    _kept.append(f)\n    return f.read()")
GROWS = ("    _cache[key] = value", "    _cache[(key, len(_cache))] = value")
NO_WAIT = ("    p.terminate()\n    p.wait()\n    return 0", "    return 0")
LINGERS = ("    t = threading.Thread(target=time.sleep, args=(0.01,))\n    t.start()\n    t.join()",
           "    t = threading.Thread(target=time.sleep, args=(30,), daemon=True)\n    t.start()")


@pytest.fixture()
def make(tmp_path, monkeypatch):
    monkeypatch.setenv("EVC_PYTHON", sys.executable)
    monkeypatch.delenv("EVC_PROFILE", raising=False)

    def _make(files):
        d = tmp_path / "repo"
        d.mkdir()
        git(d, "init", "-q", "-b", "main")
        git(d, "config", "user.name", "t")
        git(d, "config", "user.email", "t@example.invalid")
        write(d, files)
        git(d, "add", "-A")
        git(d, "commit", "-q", "-m", "base")
        return d

    return _make


def git(d, *args):
    subprocess.run(["git", "-C", str(d), *args], check=True, capture_output=True)


def write(d, files):
    for rel, text in files.items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


def of(report, kind):
    return [x for x in report["_diags"] if x.kind == kind]


BASE = {"store.py": STORE, "test_store.py": TEST_STORE}


def changed(*edits, src=STORE):
    for old, new in edits:
        assert old in src
        src = src.replace(old, new)
    return src


def test_every_test_passes_and_four_things_are_left_behind(make):
    d = make(BASE)
    write(d, {"store.py": changed(KEEPS_FILES, GROWS, NO_WAIT, LINGERS)})
    r = engine.check(d)
    assert not [x for x in r["_diags"] if x.kind in ("regress", "crash")]          # nothing a test would notice
    leaks = {x.symbol.split("::")[-1].split("#")[0]: x for x in of(r, "leak")}
    assert set(leaks) == {"read_config", "ping", "tick"}
    assert "열린 파일 +5" in leaks["read_config"].message and "c.txt" in leaks["read_config"].detail[0]
    assert "자식 프로세스 +1" in leaks["ping"].message and "sleep 30" in leaks["ping"].detail[0]
    assert "스레드 +1" in leaks["tick"].message
    assert all(x.gate == "confirm" and x.file == "store.py" for x in leaks.values())
    assert leaks["read_config"].related[0]["file"] == "test_store.py"
    grow = of(r, "growth")
    assert len(grow) == 1 and grow[0].gate == "inform" and "remember" in grow[0].message
    assert any("store.py:" in line for line in grow[0].detail)                     # where the memory that stayed was allocated
    assert r["stats"]["balance"] == dict(tests=4, candidates=4, leak=3, growth=1, collections=3)


def test_an_agent_may_not_end_its_turn_on_a_leak_and_a_person_may_confirm_it(make):
    d = make(BASE)
    write(d, {"store.py": changed(NO_WAIT)})
    assert [x.gate for x in of(engine.check(d), "leak")] == ["confirm"]
    r = engine.check(d, entry="agent")
    assert [x.gate for x in of(r, "leak")] == ["block"]
    j = next(x for x in r["diagnostics"] if x["kind"] == "leak")
    assert j["actions"] == ["fix"] and "evc ack" not in j["help"]


def test_a_change_that_leaves_nothing_more_is_quiet(make):
    d = make(BASE)
    write(d, {"store.py": changed(("    return len(_cache)", "    size = len(_cache)\n    return size"),
                                  ("    p.wait()\n    return 0", "    code = p.wait()\n    return 0 if code else 0"))})
    r = engine.check(d)
    assert not of(r, "leak") and not of(r, "growth")
    assert r["stats"]["balance"]["candidates"] == 0


def test_what_was_left_behind_before_the_change_too_is_not_the_changes_doing(make):
    leaky = changed(KEEPS_FILES, LINGERS)
    d = make(dict(BASE, **{"store.py": leaky}))
    write(d, {"store.py": leaky.replace("    return f.read()", "    text = f.read()\n    return text").replace("    return True", "    ok = True\n    return ok")})
    r = engine.check(d)
    assert not of(r, "leak"), [x.message for x in of(r, "leak")]


def test_a_thread_that_ends_a_moment_later_is_not_a_leak(make):
    d = make(BASE)
    write(d, {"store.py": changed(("    t.start()\n    t.join()", "    t.start()"))})        # 10 ms of work, not joined
    assert not of(engine.check(d), "leak")


def test_thresholds_and_levels_come_from_the_committed_policy(make):
    d = make(dict(BASE, **{"evc.toml": '[rules]\nleak = "advise"\n\n[resources]\nmemory_growth = { ratio = 1.5, bytes = 50000000 }\n'}))
    write(d, {"store.py": changed(GROWS, NO_WAIT)})
    r = engine.check(d, entry="agent")
    assert [x.gate for x in of(r, "leak")] == ["inform"] and not of(r, "growth")


def test_the_whole_suite_is_compared_when_the_change_is_outside_functions(make):
    d = make(BASE)
    write(d, {"store.py": changed(NO_WAIT, ("_kept = []", "_kept = []\nLIMIT = 10"))})
    r = engine.check(d)
    assert r["stats"]["scope"] == "all" and [x.kind for x in of(r, "leak")] == ["leak"]


def test_an_exception_comment_lifts_a_restricted_leak_but_not_an_enforced_one(make):
    kept = STORE.replace("def ping():", "def ping():  # evc: allow(leak) reaped by the supervisor")
    d = make(dict(BASE, **{"store.py": kept}))
    write(d, {"store.py": changed(NO_WAIT, src=kept)})
    assert not of(engine.check(d), "leak")
    assert [x.gate for x in of(engine.check(d, entry="agent"), "leak")] == ["block"]


def test_counting_does_not_collect_garbage_around_every_test(make):
    """Found on click: a collection whenever memory seemed left turned a 5 s suite into 92 s."""
    tests = "import store\n\n\ndef junk():\n    a = [bytearray(64) for _ in range(400)]\n    a.append(a)\n\n" + "".join(
        f"\ndef test_{i}():\n    junk()\n    assert store.ping() == 0\n" for i in range(30))
    d = make({"store.py": STORE, "test_store.py": tests})
    write(d, {"store.py": changed(("    p.wait()\n    return 0", "    code = p.wait()\n    return 0 if code else 0"))})
    r = engine.check(d)
    assert r["stats"]["balance"]["tests"] == 30 and r["stats"]["balance"]["collections"] == 0
    assert not of(r, "leak") and not of(r, "growth")


def test_a_child_that_has_ended_and_only_waits_to_be_reaped_is_not_a_leak(make):
    """Whether Python has reaped it yet is a matter of timing; a finding must not depend on that."""
    src = STORE.replace('["sleep", "30"]', '["true"]')
    d = make({"store.py": src, "test_store.py": TEST_STORE})
    write(d, {"store.py": changed(NO_WAIT, src=src)})
    for _ in range(3):
        assert not of(engine.check(d, entry="agent"), "leak")


def test_workers_a_pool_keeps_are_the_pools_not_the_tests(make):
    """Found on flask: a ThreadPoolExecutor starts a worker when it finds none idle, which is timing."""
    src = STORE + '''

from concurrent.futures import ThreadPoolExecutor

_pool = ThreadPoolExecutor(max_workers=4)


def double(x):
    return x * 2
'''
    tests = TEST_STORE + "\n\ndef test_double():\n    assert store.double(2) == 4\n"
    d = make({"store.py": src, "test_store.py": tests})
    write(d, {"store.py": src.replace("    return x * 2", "    return _pool.submit(lambda: x * 2).result()")})
    assert not of(engine.check(d, entry="agent"), "leak")


# --- found by an independent review before release (CHANGELOG, 0.5.0) -------------------------------
SINGLETON = '''import functools

_log = None


def log(msg):
    global _log
    if _log is None:
        _log = open("app.log", "a")          # opened on first use and kept, on purpose
    _log.write(msg)


@functools.lru_cache(maxsize=None)
def table():
    return [str(i) * 40 for i in range(20000)]  # built once


def total(xs):
    return sum(xs)


def double(x):
    return x * 2
'''
TEST_SINGLETON = "import app\n\n\ndef test_total():\n    assert app.total([1, 2]) == 3\n\n\ndef test_double():\n    assert app.double(2) == 4\n"


def test_review_what_is_set_up_once_and_kept_is_not_left_behind_again(make):
    d = make({"app.py": SINGLETON, "test_app.py": TEST_SINGLETON})
    write(d, {"app.py": SINGLETON.replace("    return sum(xs)", '    log("total\\n")\n    return sum(xs)')
              .replace("    return x * 2", "    return x * 2 if table() else 0")})
    r = engine.check(d, entry="agent")
    assert not of(r, "leak") and not of(r, "growth"), [x.message for x in r["_diags"]]
    assert any(x.symbol == "<balance-unsure>" and "test_total" in x.message for x in of(r, "note"))    # said, not dropped


def test_review_an_acknowledged_leak_is_the_same_finding_on_the_next_run(make):
    d = make(BASE)
    write(d, {"store.py": changed(KEEPS_FILES, NO_WAIT, LINGERS)})
    a = {(x.id, x.fingerprint) for x in of(engine.check(d), "leak")}
    b = {(x.id, x.fingerprint) for x in of(engine.check(d), "leak")}
    assert len(a) == 3 and a == b


def test_review_a_thread_that_ends_by_itself_within_the_grace_is_not_a_leak(make):
    d = make(BASE)
    write(d, {"store.py": changed(("    t = threading.Thread(target=time.sleep, args=(0.01,))\n    t.start()\n    t.join()",
                                   "    t = threading.Timer(0.8, lambda: None)\n    t.start()"))})
    assert not of(engine.check(d, entry="agent"), "leak")


def test_review_a_leak_in_the_teardown_of_a_shared_fixture_is_at_least_said(make):
    src = "_open = []\n\n\ndef acquire(path):\n    f = open(path, 'w')\n    _open.append(f)\n    return f\n\n\ndef release(f):\n    f.close()\n\n\ndef use(f):\n    return f.name\n"
    tests = ("import pytest\nimport res\n\n\n@pytest.fixture(scope='module')\ndef handle(tmp_path_factory):\n"
             "    f = res.acquire(tmp_path_factory.mktemp('d') / 'x')\n    yield f\n    res.release(f)\n\n\n"
             "def test_one(handle):\n    assert res.use(handle)\n\n\ndef test_two(handle):\n    assert res.use(handle)\n")
    d = make({"res.py": src, "test_res.py": tests})
    write(d, {"res.py": src.replace("    f.close()", "    pass")})
    r = engine.check(d)
    assert of(r, "leak") or any(x.symbol == "<balance-unsure>" for x in of(r, "note")), [x.message for x in r["_diags"]]


def test_review_findings_about_the_whole_change_look_at_every_file_for_path_rules(make):
    d = make(dict(BASE, **{"evc.toml": '[[override]]\npaths = ["aaa/**"]\nleak = "off"\n', "aaa/__init__.py": "",
                           "aaa/first.py": "X = 1\n"}))
    write(d, {"aaa/first.py": "X = 2\n", "store.py": changed(NO_WAIT)})
    assert [x.gate for x in of(engine.check(d, entry="agent"), "leak")] == ["block"]
