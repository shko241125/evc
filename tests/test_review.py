"""Regression tests for the defects an independent review found in 0.2.0 (see CHANGELOG, 0.3.0).

Each test builds a tiny repository, commits it, makes an uncommitted change and asks evc.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evc import engine  # noqa: E402

CALC = '''def add(a, b):
    return a + b


def sub(a, b):
    return a - b


def mul(a, b):
    return a * b
'''
TEST_CALC = '''from calc import add, mul, sub


def test_add():
    assert add(1, 2) == 3


def test_sub():
    assert sub(3, 1) == 2


def test_mul():
    assert mul(2, 3) == 6
'''


@pytest.fixture()
def make(tmp_path, monkeypatch):
    monkeypatch.setenv("EVC_PYTHON", sys.executable)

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


def kinds(report):
    return sorted(d.kind for d in report["_diags"])


def blocks(report):
    return [d for d in report["_diags"] if d.gate == "block"]


# --- 1. removed code ------------------------------------------------------------------------------
def test_deleting_a_function_runs_the_tests_that_used_it(make):
    d = make({"calc.py": CALC, "tests/test_calc.py": TEST_CALC})
    write(d, {"calc.py": CALC.replace("def sub(a, b):\n    return a - b\n\n\n", "")})
    r = engine.check(d)
    assert [x.kind for x in blocks(r)] == ["regress"]
    assert r["removed"] == [dict(file="calc.py", qualname="sub")]
    assert r["stats"]["scope"] == "all"


def test_renaming_a_function_or_a_module_is_not_just_a_new_function(make):
    d = make({"calc.py": CALC, "tests/test_calc.py": TEST_CALC})
    write(d, {"calc.py": CALC.replace("def sub(", "def subtract(")})
    assert [x.kind for x in blocks(engine.check(d))] == ["regress"]
    git(d, "checkout", "--", ".")
    git(d, "mv", "calc.py", "calc2.py")
    assert [x.kind for x in blocks(engine.check(d))] == ["regress"]


def test_deleting_a_module_constant_is_a_wide_change(make):
    d = make({"calc.py": "LIMIT = 10\n\n\ndef clamp(x):\n    return min(x, LIMIT)\n\n\ndef safe(x):\n    return x\n",
              "tests/test_calc.py": "from calc import clamp\n\n\ndef test_clamp():\n    assert clamp(99) == 10\n"})
    write(d, {"calc.py": "def clamp(x):\n    return min(x, LIMIT)\n\n\ndef safe(x):\n    return x\n"})
    r = engine.check(d)
    assert [x.kind for x in blocks(r)] == ["regress"]
    assert not r["functions"]                              # nothing is blamed on the unrelated neighbour


# --- 2. changed lines that carry no statement of their own ----------------------------------------
def test_except_clause_and_decorator_changes_are_seen(make):
    src = ("def safe(f):\n    return f\n\n\n@safe\ndef div(a, b):\n    try:\n        return a / b\n"
           "    except ZeroDivisionError:\n        return 0\n")
    d = make({"calc.py": src, "tests/test_calc.py": "from calc import div\n\n\ndef test_div0():\n    assert div(1, 0) == 0\n"})
    write(d, {"calc.py": src.replace("except ZeroDivisionError:", "except KeyError:")})
    r = engine.check(d)
    assert [x.kind for x in blocks(r)] == ["regress"]
    assert [f["qualname"] for f in r["functions"]] == ["div"]
    write(d, {"calc.py": src.replace("@safe\n", "@str\n")})
    assert [x.kind for x in blocks(engine.check(d))] == ["regress"]


def test_comments_and_docstrings_change_nothing(make):
    d = make({"calc.py": CALC, "tests/test_calc.py": TEST_CALC})
    write(d, {"calc.py": '"""Arithmetic."""\n# a comment\n' + CALC.replace("    return a + b", '    """Add."""\n    return a + b  # sum')})
    r = engine.check(d)
    assert r["stats"]["behavior"] == "not needed" and not r["_diags"]


# --- 3. a head run that never got to run tests ---------------------------------------------------
def test_pytest_failing_to_start_on_the_change_is_a_failure_not_silence(make):
    d = make({"calc.py": "DEFAULT = 1\n\n\ndef add(a, b=DEFAULT):\n    return a + b\n",
              "tests/conftest.py": "from calc import DEFAULT\n",
              "tests/test_calc.py": "from calc import add\n\n\ndef test_add():\n    assert add(1) == 2\n"})
    write(d, {"calc.py": "BASE = 1\n\n\ndef add(a, b=BASE):\n    return a + b\n"})
    r = engine.check(d)
    assert [x.kind for x in blocks(r)] == ["regress"]
    assert any("실행하지 못했다" in line for x in blocks(r) for line in x.detail)


# --- 5. tests that are affected without calling the function themselves ---------------------------
def test_a_call_at_import_time_makes_the_run_wide(make):
    d = make({"calc.py": "def load_rate():\n    return 2\n\n\nRATE = load_rate()\n\n\ndef price(x):\n    return x * RATE\n",
              "tests/test_calc.py": "from calc import price\n\n\ndef test_price():\n    assert price(2) == 4\n"})
    write(d, {"calc.py": "def load_rate():\n    return 3\n\n\nRATE = load_rate()\n\n\ndef price(x):\n    return x * RATE\n"})
    assert [x.kind for x in blocks(engine.check(d))] == ["regress"]


def test_a_call_inside_a_session_fixture_makes_the_run_wide(make):
    d = make({"db.py": "def make_db():\n    return {'n': 1}\n",
              "tests/conftest.py": "import pytest\nfrom db import make_db\n\n\n@pytest.fixture(scope='session')\ndef db():\n    return make_db()\n",
              "tests/test_a.py": "def test_a(db):\n    assert db['n'] == 1\n",
              "tests/test_b.py": "def test_b(db):\n    assert db['n'] == 1\n\n\ndef test_c(db):\n    assert db['n'] == 1\n"})
    write(d, {"db.py": "def make_db():\n    return {'n': 2}\n"})
    r = engine.check(d)
    assert r["stats"]["scope"] == "all"
    assert sum(len(x.detail) for x in blocks(r)) == 3      # all three users of the fixture, not only the first


# --- 6. what counts as a test file ----------------------------------------------------------------
def test_a_production_module_named_like_a_test_is_part_of_the_change(make):
    d = make({"app/__init__.py": "", "app/core.py": "def run():\n    return 1\n",
              "tests/test_core.py": "from app.core import run\n\n\ndef test_run():\n    assert run() == 1\n"})
    write(d, {"app/test_mode.py": "ENABLED = False\n",
              "app/core.py": "from app.test_mode import ENABLED\n\n\ndef run():\n    return 2 if ENABLED else 1\n"})
    assert not blocks(engine.check(d))


def test_a_new_file_in_the_tests_directory_does_not_soften_a_regression(make):
    d = make({"calc.py": CALC, "tests/test_calc.py": TEST_CALC})
    write(d, {"calc.py": CALC.replace("return a - b", "return a + b"), "tests/output.log": "x\n"})
    assert [x.kind for x in blocks(engine.check(d))] == ["regress"]


# --- 9. cache -------------------------------------------------------------------------------------
def test_a_run_cut_off_by_a_small_budget_is_not_reused_for_a_larger_one(make):
    d = make({"calc.py": CALC,
              "tests/test_calc.py": "import time\nfrom calc import mul\n\n\ndef test_slow():\n    time.sleep(4)\n    assert mul(2, 3) == 6\n"})
    write(d, {"calc.py": CALC.replace("return a * b", "return a + b")})
    first = engine.check(d, budget=2)
    assert not blocks(first) and "note" in kinds(first)
    second = engine.check(d, budget=60)
    assert second["stats"]["base_cached"] is False
    assert [x.kind for x in blocks(second)] == ["regress"]


def test_tests_that_write_files_do_not_change_the_reference_copy(make):
    d = make({"calc.py": CALC, "data/seen.txt": "",
              "tests/test_calc.py": ("from pathlib import Path\nfrom calc import mul\n\n\ndef test_mul():\n"
                                     "    f = Path(__file__).parent.parent / 'data' / 'seen.txt'\n"
                                     "    assert f.read_text() == ''\n    f.write_text('x')\n    assert mul(2, 3) == 6\n")})
    write(d, {"calc.py": CALC.replace("return a + b", "return b + a")})
    engine.check(d)
    base = next((d / ".evc" / "cache").glob("*/base/data/seen.txt"))
    assert base.read_text() == ""
    write(d, {"calc.py": CALC.replace("return a * b", "return a + b")})
    assert [x.kind for x in blocks(engine.check(d))] == ["regress"]


# --- 10. syntax ------------------------------------------------------------------------------------
def test_a_file_that_never_parsed_is_not_a_new_syntax_error(make):
    d = make({"calc.py": CALC, "fixtures/bad.py": "def broken(:\n", "tests/test_calc.py": TEST_CALC})
    write(d, {"fixtures/bad.py": "def broken(:\n    pass\n"})
    assert "syntax" not in kinds(engine.check(d))
    write(d, {"calc.py": "def add(:\n"})
    assert "syntax" in kinds(engine.check(d))


# --- 14. values that differ only by where the copy lives, or do not show at all --------------------
def test_paths_inside_the_repository_compare_equal_across_copies(make):
    d = make({"calc.py": "from pathlib import Path\n\n\ndef data_file():\n    return Path(__file__).parent / 'a.txt'\n",
              "tests/test_calc.py": "from calc import data_file\n\n\ndef test_it():\n    assert data_file().name == 'a.txt'\n"})
    write(d, {"calc.py": "from pathlib import Path\n\n\ndef data_file():\n    here = Path(__file__).parent\n    return here / 'a.txt'\n"})
    r = engine.check(d)
    assert [f["status"] for f in r["functions"]] == ["same"]


def test_objects_without_a_repr_are_compared_by_their_attributes(make):
    src = "class Order:\n    def __init__(self, total):\n        self.total = total\n\n\ndef make_order(n):\n    return Order(n * 1)\n"
    d = make({"calc.py": src, "tests/test_calc.py": "from calc import make_order\n\n\ndef test_it():\n    assert make_order(2)\n"})
    write(d, {"calc.py": src.replace("n * 1", "n * 100")})
    r = engine.check(d)
    assert [f["status"] for f in r["functions"]] == ["changed"]


# --- 15. weakened tests ---------------------------------------------------------------------------
@pytest.mark.parametrize("change", [
    lambda s: s.replace("class TestA:", "@pytest.mark.skip\nclass TestA:"),
    lambda s: s.replace("import pytest\n", "import pytest\n\npytestmark = pytest.mark.skip\n"),
    lambda s: s.replace("        assert True", "        return\n        assert True"),
])
def test_class_level_module_level_and_early_return_weakening(make, change):
    test = "import pytest\n\n\nclass TestA:\n    def test_one(self):\n        assert True\n"
    d = make({"calc.py": CALC, "tests/test_a.py": test})
    write(d, {"tests/test_a.py": change(test)})
    assert kinds(engine.check(d)) == ["integrity"]


def test_renaming_a_test_file_is_not_deleting_its_tests(make):
    d = make({"calc.py": CALC, "tests/test_calc.py": TEST_CALC})
    git(d, "mv", "tests/test_calc.py", "tests/test_calc_basic.py")
    assert "integrity" not in kinds(engine.check(d))


# --- found by replaying real commits (CHANGELOG, 0.3.1) -------------------------------------------

def test_a_failure_that_does_not_reproduce_does_not_block(make, tmp_path):
    """celery: a test whose teardown fails now and then failed in the changed run only."""
    counter = tmp_path / "runs"
    d = make({"calc.py": "RATE = 2\n\n\n" + CALC, "test_calc.py": TEST_CALC + f'''

def test_moody():
    from pathlib import Path
    p = Path({str(counter)!r})
    n = int(p.read_text()) + 1 if p.exists() else 1
    p.write_text(str(n))
    assert n != 2          # fails on the second run of the suite, whatever the code is
'''})
    write(d, {"calc.py": "RATE = 3\n\n\n" + CALC.replace("return a * b", "return b * a")})
    r = engine.check(d)
    assert r["stats"]["scope"] == "all" and r["stats"]["unsteady_tests"] == 1
    assert "regress" not in kinds(r)
    assert any(x.symbol == "<unsteady>" for x in r["_diags"])


def test_a_failure_that_reproduces_still_blocks(make):
    d = make({"calc.py": "RATE = 2\n\n\n" + CALC, "test_calc.py": TEST_CALC})
    write(d, {"calc.py": "RATE = 3\n\n\n" + CALC.replace("return a * b", "return a + b")})
    r = engine.check(d)
    assert "regress" in kinds(r) and "unsteady_tests" not in r["stats"]


def test_generated_files_the_package_needs_are_borrowed_from_the_working_tree(make):
    """pipx: src/pipx/version.py is written by the build backend and ignored by git."""
    d = make({".gitignore": "pkg/_version.py\n", "pkg/__init__.py": "from ._version import version\n",
              "pkg/calc.py": CALC, "test_calc.py": TEST_CALC.replace("from calc", "from pkg.calc")})
    write(d, {"pkg/_version.py": "version = '1.0'\n",
              "pkg/calc.py": CALC.replace("return a * b", "return a + b")})
    r = engine.check(d)
    assert r["stats"]["behavior"] == "ran" and "regress" in kinds(r)


def test_a_failure_that_depends_on_test_order_still_blocks(make):
    """Passes alone, fails after test_add on the changed code, every time: that is the change."""
    d = make({"calc.py": CALC, "test_calc.py": TEST_CALC})
    write(d, {"calc.py": "_calls = []\n\n\n" + CALC.replace("    return a + b", "    _calls.append(1)\n    return a + b")
              .replace("return a * b", "return a * b if not _calls else 0")})
    r = engine.check(d)
    assert [x.kind for x in blocks(r)] == ["regress"]
    assert any("단독으로 실행하면 통과" in line for x in blocks(r) for line in x.detail)


def test_a_failure_the_recorder_itself_causes_does_not_block(make):
    """flask: recording the arguments of a function (repr) touched the request object."""
    src = "def handle(req):\n    return req.n\n"
    test = '''from app import handle


class Req:
    def __init__(self):
        self.n, self.seen = 1, 0

    def __repr__(self):
        self.seen += 1
        return "Req"


def test_handle():
    r = Req()
    assert handle(r) == 1
    assert r.seen <= 1          # tolerates one look, not two
'''
    d = make({"app.py": src, "test_app.py": test})
    write(d, {"app.py": "def peek(req):\n    return req.n\n\n\ndef handle(req):\n    return peek(req)\n"})
    r = engine.check(d)
    assert not blocks(r) and r["stats"]["unsteady_tests"] == 1
