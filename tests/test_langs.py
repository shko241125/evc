"""Other languages (evc/langs.py, evc/outcomes.py): Go, TypeScript/JavaScript, Python's type checker.

Each test builds a tiny repository, commits it, makes an uncommitted change and asks evc.
A test is skipped where its toolchain is not installed.
"""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evc import engine  # noqa: E402

needs_go = pytest.mark.skipif(not shutil.which("go"), reason="go is not installed")
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
needs_tsc = pytest.mark.skipif(not shutil.which("tsc"), reason="tsc is not installed")

GO_MOD = "module example.com/shop\n\ngo 1.21\n"
CART_GO = '''package cart

type Item struct {
	Name  string
	Price int
	Qty   int
}

func Total(items []Item) int {
	t := 0
	for _, it := range items {
		t += it.Price * it.Qty
	}
	if t > 1000 {
		t -= t / 10
	}
	return t
}

func Label(it Item) string {
	if it.Qty > 99 {
		return it.Name + " (bulk)"
	}
	return it.Name
}
'''
CART_TEST_GO = '''package cart

import "testing"

func TestTotal(t *testing.T) {
	if got := Total([]Item{{"a", 10, 2}}); got != 20 {
		t.Fatalf("got %d", got)
	}
}

func TestTotalBulk(t *testing.T) {
	if got := Total([]Item{{"a", 100, 20}}); got != 1800 {
		t.Fatalf("got %d", got)
	}
}

func TestLabel(t *testing.T) {
	if Label(Item{"pen", 1, 1}) != "pen" {
		t.Fatal("label")
	}
}
'''
REPORT_GO = '''package report

import "example.com/shop/cart"

func Line(it cart.Item) string {
	return cart.Label(it)
}
'''

PACKAGE_JSON = '{"name": "shop", "type": "module", "scripts": {"test": "node --test"}}\n'
TSCONFIG = ('{"compilerOptions": {"strict": true, "noEmit": true, "module": "nodenext", "target": "es2022",\n'
            ' "allowImportingTsExtensions": true, "types": [], "skipLibCheck": true}, "include": ["src"]}\n')
CART_TS = '''export interface Item { name: string; price: number; qty: number }

export function total(items: Item[]): number {
  let t = 0;
  for (const it of items) t += it.price * it.qty;
  if (t > 1000) t -= t / 10;
  return t;
}

export function label(it: Item): string {
  return it.name;
}
'''
CART_TEST_TS = '''import { test, describe } from 'node:test';
import assert from 'node:assert/strict';
import { total, label } from '../src/cart.ts';

describe('total', () => {
  test('sums', () => { assert.equal(total([{ name: 'a', price: 10, qty: 2 }]), 20); });
  test('bulk', () => { assert.equal(total([{ name: 'a', price: 100, qty: 20 }]), 1800); });
});
test('label', () => { assert.equal(label({ name: 'pen', price: 1, qty: 1 }), 'pen'); });
'''


@pytest.fixture()
def make(tmp_path, monkeypatch):
    monkeypatch.setenv("EVC_PYTHON", sys.executable)
    monkeypatch.setenv("GOFLAGS", "-mod=mod")
    monkeypatch.setenv("GOCACHE", str(tmp_path.parent / "gocache"))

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


def of(report, kind):
    return [d for d in report["_diags"] if d.kind == kind]


CALC_PY = "def add(a, b):\n    return a + b\n"
TEST_CALC_PY = "from app.calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"

GO = {"go.mod": GO_MOD, "cart/cart.go": CART_GO, "cart/cart_test.go": CART_TEST_GO, "report/report.go": REPORT_GO}
TS = {"package.json": PACKAGE_JSON, "tsconfig.json": TSCONFIG, "src/cart.ts": CART_TS, "test/cart.test.ts": CART_TEST_TS}


# --- Go -------------------------------------------------------------------------------------------
@needs_go
def test_go_a_new_compile_error_blocks_and_names_the_file_it_breaks(make):
    d = make(GO)
    write(d, {"cart/cart.go": CART_GO.replace("func Label(it Item) string {", "func Label(it Item, short bool) string {")})
    r = engine.check(d)
    errs = of(r, "compile")
    assert {e.file for e in errs} == {"report/report.go", "cart/cart_test.go"}      # callers nobody edited
    assert all(any("고치지 않았다" in line for line in e.detail) for e in errs)
    assert errs[0].gate == "block"
    # The pre-change tests no longer build either. That is the compile error's consequence,
    # said once as a note, not a second block.
    assert "regress" not in kinds(r)
    assert any(d.symbol.startswith("<unbuilt") for d in r["_diags"])


@needs_go
def test_go_errors_that_were_there_before_are_not_the_changes_doing(make):
    d = make(dict(GO, **{"report/old.go": 'package report\n\nimport "fmt"\n\nfunc Old() { fmt.Printf("%d", "x") }\n'}))
    write(d, {"cart/cart.go": CART_GO.replace('return it.Name + " (bulk)"', 'return it.Name + " [bulk]"')})
    r = engine.check(d)
    assert not of(r, "compile")
    assert r["stats"]["compilers"]["go vet"]["base"] == 1


@needs_go
def test_go_an_untouched_test_that_fails_blocks_and_an_edited_one_asks(make):
    d = make(GO)
    write(d, {"cart/cart.go": CART_GO.replace("t -= t / 10", "t -= t / 5")})
    r = engine.check(d)
    assert [x.kind for x in r["_diags"] if x.gate == "block"] == ["regress"]
    assert "TestTotalBulk" in of(r, "regress")[0].message
    assert of(r, "regress")[0].related[0]["file"] == "cart/cart_test.go"
    write(d, {"cart/cart_test.go": CART_TEST_GO.replace("1800", "1600")})
    r = engine.check(d)
    assert "regress" not in kinds(r) and "pinned" in kinds(r)


@needs_go
def test_go_changed_lines_no_pre_change_test_ran_are_reported(make):
    d = make(GO)
    write(d, {"cart/cart.go": CART_GO.replace('return it.Name + " (bulk)"', 'return it.Name + " [bulk]"')})
    r = engine.check(d)
    u = of(r, "unverified")
    assert len(u) == 1 and u[0].file == "cart/cart.go" and u[0].line == 22
    assert not [x for x in r["_diags"] if x.gate != "inform"]


@needs_go
def test_go_removing_a_test_and_a_syntax_error_are_found_without_running_anything(make):
    d = make(GO)
    write(d, {"cart/cart_test.go": CART_TEST_GO[:CART_TEST_GO.index("func TestLabel")],
              "cart/cart.go": CART_GO.replace("return t\n}", "return t\n")})
    r = engine.check(d, with_behavior=False)
    assert kinds(r) == ["integrity", "integrity", "syntax"]
    assert "TestLabel" in of(r, "integrity")[0].message + of(r, "integrity")[1].message


# --- TypeScript -----------------------------------------------------------------------------------
@needs_node
@needs_tsc
def test_ts_a_new_type_error_blocks(make):
    d = make(TS)
    write(d, {"src/cart.ts": CART_TS.replace("return it.name;", "return it.qty;")})
    r = engine.check(d)
    errs = of(r, "compile")
    assert len(errs) == 1 and errs[0].file == "src/cart.ts" and errs[0].line == 11
    assert "TS2322" in errs[0].detail[0]


@needs_node
def test_ts_an_untouched_test_that_fails_blocks_and_an_edited_one_asks(make):
    d = make(TS)
    write(d, {"src/cart.ts": CART_TS.replace("t -= t / 10", "t -= t / 5")})
    r = engine.check(d)
    assert [x.kind for x in r["_diags"] if x.gate == "block"] == ["regress"]
    assert "total > bulk" in of(r, "regress")[0].message
    write(d, {"test/cart.test.ts": CART_TEST_TS.replace("1800", "1600")})
    r = engine.check(d)
    assert "regress" not in kinds(r) and "pinned" in kinds(r)
    assert r["stats"]["languages"]["js"]["base_cached"] is True


@needs_node
def test_ts_a_change_that_breaks_nothing_is_quiet(make):
    d = make(TS)
    write(d, {"src/cart.ts": CART_TS.replace("let t = 0;", "let t = 0; // sum")})
    r = engine.check(d)
    assert not [x for x in r["_diags"] if x.gate != "inform"], [x.message for x in r["_diags"]]
    assert r["stats"]["languages"]["js"]["tests"] == 3


@needs_node
def test_ts_changed_lines_no_pre_change_test_ran_are_reported(make):
    src = CART_TS.replace("  return it.name;\n", "  if (it.qty > 99) {\n    return it.name + ' (bulk)';\n  }\n  return it.name;\n")
    d = make(dict(TS, **{"src/cart.ts": src, "src/other.ts": "export function idle(): number {\n  return 1;\n}\n"}))
    write(d, {"src/cart.ts": src.replace("' (bulk)'", "' [bulk]'"),
              "src/other.ts": "export function idle(): number {\n  return 2;\n}\n"})
    r = engine.check(d)
    u = {x.file: x for x in of(r, "unverified")}
    assert u["src/cart.ts"].line == 12                    # the branch no test enters
    assert "src/other.ts" in u                            # a file no test loads
    assert r["stats"]["languages"]["js"]["level"] == 2
    assert not [x for x in r["_diags"] if x.gate != "inform"]


@needs_node
def test_a_changed_data_file_the_tests_read_is_checked(make):
    d = make({"package.json": PACKAGE_JSON, "rates.json": '{"bulk": 10}\n',
              "src/rate.js": "import { readFileSync } from 'node:fs';\n"
                             "export const bulk = () => JSON.parse(readFileSync(new URL('../rates.json', import.meta.url))).bulk;\n",
              "test/rate.test.js": "import { test } from 'node:test';\nimport assert from 'node:assert';\n"
                                   "import { bulk } from '../src/rate.js';\n"
                                   "test('bulk rate', () => { assert.equal(bulk(), 10); });\n"})
    write(d, {"rates.json": '{"bulk": 20}\n'})
    assert [x.kind for x in engine.check(d)["_diags"] if x.gate == "block"] == ["regress"]


@needs_node
def test_js_weakened_tests_and_syntax_errors(make):
    d = make({"package.json": PACKAGE_JSON, "src/a.js": "export const one = () => 1;\n",
              "test/a.test.js": "import { test } from 'node:test';\nimport assert from 'node:assert';\n"
                                "import { one } from '../src/a.js';\n"
                                "test('one', () => { assert.equal(one(), 1); });\n"
                                "test('still one', () => { assert.equal(one(), 1); });\n"})
    write(d, {"src/a.js": "export const one = () => { return 1;\n",
              "test/a.test.js": "import { test } from 'node:test';\nimport assert from 'node:assert';\n"
                                "import { one } from '../src/a.js';\n"
                                "test.skip('one', () => { assert.equal(one(), 1); });\n"})
    r = engine.check(d, with_behavior=False)
    assert kinds(r) == ["integrity", "integrity", "integrity", "syntax"]


# --- Python's type checker ------------------------------------------------------------------------
def _has_mypy():
    return subprocess.run([sys.executable, "-m", "mypy", "--version"], capture_output=True).returncode == 0


@pytest.mark.skipif(not _has_mypy(), reason="mypy is not installed")
def test_python_new_type_errors_block_where_the_project_uses_mypy(make):
    files = {"mypy.ini": "[mypy]\n", "calc.py": "def add(a: int, b: int) -> int:\n    return a + b\n\n\n"
             "def old() -> int:\n    return 'x'\n",
             "test_calc.py": "from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"}
    d = make(files)
    write(d, {"calc.py": files["calc.py"].replace("return a + b", "return str(a + b)")})
    r = engine.check(d)
    errs = of(r, "compile")
    assert len(errs) == 1 and errs[0].line == 2 and "str" in errs[0].message       # old()'s error is HEAD's
    assert r["stats"]["compilers"]["mypy"] == dict(r["stats"]["compilers"]["mypy"], base=1, head=2, new=1)


@pytest.mark.skipif(not _has_mypy(), reason="mypy is not installed")
def test_python_a_type_checker_the_project_did_not_configure_only_informs(make):
    d = make({"calc.py": "def add(a: int, b: int) -> int:\n    return a + b\n"})
    write(d, {"calc.py": "def add(a: int, b: int) -> int:\n    return str(a + b)\n"})
    r = engine.check(d)
    assert [x.kind for x in r["_diags"] if x.gate != "inform"] == []
    assert len(of(r, "suspect")) == 1 and of(r, "suspect")[0].line == 2


def test_node_test_script_flags_are_kept(tmp_path):
    from evc.langs import JS
    (tmp_path / "package.json").write_text('{"scripts": {"test": "node --import tsx --test \\"test/**/*.ts\\" && echo ok"}}')
    cmd, _ = JS().test_cmd(tmp_path, tmp_path, tmp_path / "o", None, None)
    assert cmd[:4] == ["node", "--import", "tsx", "--test"] and cmd[-1] == "test/**/*.ts" and "echo" not in cmd


# --- result formats read without the tool at hand --------------------------------------------------
def test_jest_and_vitest_json_results_are_read(tmp_path):
    """The JSON both runners write with --json / --reporter=json. Not checked against a real run here."""
    from evc.langs import JS
    snap = tmp_path / "snap"
    snap.mkdir()
    out = tmp_path / "out.json"
    out.write_text('''{"numTotalTests": 3, "testResults": [
      {"name": "%s/test/cart.test.ts", "status": "failed", "assertionResults": [
         {"fullName": "total sums", "title": "sums", "status": "passed"},
         {"fullName": "total bulk", "title": "bulk", "status": "failed"},
         {"fullName": "total later", "title": "later", "status": "pending"}]},
      {"name": "%s/test/broken.test.ts", "status": "failed", "assertionResults": [], "message": "SyntaxError"}]}'''
                   % (snap, snap))
    outcomes, broken = JS().parse_tests("", out, snap)
    assert outcomes == {"test/cart.test.ts::total sums": "passed", "test/cart.test.ts::total bulk": "failed",
                        "test/cart.test.ts::total later": "skipped"}
    assert broken == {"test/broken.test.ts"}


# --- found by an independent review of 0.4.0 before release (CHANGELOG) ----------------------------
PKG_JS = '{"name": "shop", "type": "module", "scripts": {"test": "node --test"}}\n'
CART_JS = '''export function total(items) {
  let t = 0;
  for (const it of items) t += it.price * it.qty;
  if (t > 1000) t -= t / 10;
  return t;
}
export function label(it) { return it.name; }
'''
CART_TEST_JS = '''import { test } from 'node:test';
import assert from 'node:assert/strict';
import { total, label } from '../src/cart.js';
test('sums', () => { assert.equal(total([{ name: 'a', price: 10, qty: 2 }]), 20); });
test('bulk', () => { assert.equal(total([{ name: 'a', price: 100, qty: 20 }]), 1800); });
test('label', () => { assert.equal(label({ name: 'pen' }), 'pen'); });
'''
JSP = {"package.json": PKG_JS, "src/cart.js": CART_JS, "test/cart.test.js": CART_TEST_JS}
BREAK_JS = ("t -= t / 10", "t -= t / 5")


def gates(report, gate="block"):
    return [x.kind for x in report["_diags"] if x.gate == gate]


@needs_go
@needs_node
def test_review_syntax_that_never_parsed_is_not_a_new_syntax_error(make):
    app = "export function App() {\n  return <div>hello</div>;\n}\n"
    bad = "package bad\n\n// fixture: the parser must reject this\nfunc ( {\n"
    d = make(dict(GO, **{"package.json": PKG_JS, "src/App.js": app, "cart/testdata/bad.go": bad, "cart/gen.go": bad}))
    write(d, {"src/App.js": app.replace("hello", "hello world"), "cart/gen.go": bad.replace("must", "has to"),
              "cart/testdata/bad.go": bad.replace("must", "has to")})
    assert "syntax" not in kinds(engine.check(d, with_behavior=False))
    assert engine.check_file_fast(d, "src/App.js") == []


@needs_go
@needs_node
def test_review_new_code_in_a_directory_named_like_tests_reaches_the_changed_copy(make):
    d = make(dict(GO, **JSP, **{"app/__init__.py": "", "app/calc.py": CALC_PY, "tests/test_calc.py": TEST_CALC_PY}))
    write(d, {"src/__mocks__/clock.js": "export const now = () => 0;\n",
              "src/cart.js": "import { now } from './__mocks__/clock.js';\n" + CART_JS + "export const stamp = () => now();\n",
              "cmd/test/run.go": "package test\n\nfunc Run() int { return 0 }\n",
              "cart/cart.go": CART_GO.replace("package cart\n", 'package cart\n\nimport "example.com/shop/cmd/test"\n\nvar _ = test.Run\n'),
              "app/testing/clock.py": "def now():\n    return 0\n",
              "app/calc.py": "from app.testing.clock import now\n\n\n" + CALC_PY + "\n\ndef stamp():\n    return now()\n"})
    assert gates(engine.check(d)) == []


@needs_go
def test_review_production_code_in_a_directory_named_test_is_still_code(make):
    run = "package test\n\nfunc Run(n int) int {\n\treturn n * 2\n}\n"
    run_t = 'package test\n\nimport "testing"\n\nfunc TestRun(t *testing.T) {\n\tif Run(2) != 4 {\n\t\tt.Fatal("run")\n\t}\n}\n'
    d = make(dict(GO, **{"cmd/test/run.go": run, "cmd/test/run_test.go": run_t}))
    write(d, {"cmd/test/run.go": run.replace("n * 2", "n * 3")})
    assert gates(engine.check(d)) == ["regress"]


@pytest.mark.skipif(not _has_mypy(), reason="mypy is not installed")
def test_review_what_lies_around_in_the_working_tree_is_not_compared(make):
    calc = "def add(a: int, b: int) -> int:\n    return a + b\n"
    d = make({"mypy.ini": "[mypy]\n", ".gitignore": "scratch/\n", "__init__.py": "", "calc.py": calc + "\n\ndef old() -> int:\n    return 'x'\n"})
    write(d, {"scratch/try_it.py": "x: int = 'not an int'\n",                      # ignored by git, seen by `mypy .`
              "calc.py": calc + "\n\ndef old() -> int:\n    return 'x'\n\n\ndef sub(a: int, b: int) -> int:\n    return a - b\n"})
    r = engine.check(d)
    assert not of(r, "compile") and not [x for x in of(r, "note") if "mypy" in x.message]
    assert r["stats"]["compilers"]["mypy"]["base"] == 1          # a root with __init__.py: HEAD's copy was really checked


@pytest.mark.skipif(not _has_mypy(), reason="mypy is not installed")
def test_review_a_message_that_quotes_a_line_number_is_the_same_message_after_lines_move(make):
    src = "def f() -> int:\n    return 1\n\n\ndef f() -> int:\n    return 2\n"
    d = make({"mypy.ini": "[mypy]\n", "calc.py": src})
    write(d, {"calc.py": "import os\n\n" + src + "\nCWD = os.getcwd()\n"})
    assert not of(engine.check(d), "compile")


@needs_go
def test_review_a_renamed_file_takes_its_old_findings_along(make):
    d = make(dict(GO, **{"report/old.go": 'package report\n\nimport "fmt"\n\nfunc Old() { fmt.Printf("%d\\n", "x") }\n'}))
    git(d, "mv", "report/old.go", "report/legacy.go")
    assert not of(engine.check(d), "compile")


@needs_go
def test_review_a_checker_that_could_not_run_at_head_is_not_a_clean_head(make, monkeypatch):
    d = make(dict(GO, **{"report/old.go": 'package report\n\nimport "fmt"\n\nfunc Old() { fmt.Printf("%d\\n", "x") }\n'}))
    write(d, {"cart/cart.go": CART_GO.replace('" (bulk)"', '" [bulk]"')})
    monkeypatch.setenv("GOFLAGS", "-mod=mod -notaflag")
    r = engine.check(d)
    assert not of(r, "compile") and any("go vet" in x.message for x in of(r, "note"))
    monkeypatch.setenv("GOFLAGS", "-mod=mod")
    assert not of(engine.check(d), "compile")               # and the failed run was not remembered as "no findings"


@needs_go
@needs_node
def test_review_projects_below_the_repository_root_are_checked(make):
    d = make({"README.md": "x\n", **{"backend/" + k: v for k, v in GO.items()}, **{"web/" + k: v for k, v in JSP.items()}})
    write(d, {"backend/cart/cart.go": CART_GO.replace(*BREAK_JS), "web/src/cart.js": CART_JS.replace(*BREAK_JS)})
    r = engine.check(d)
    assert sorted((x.kind, x.file) for x in r["_diags"] if x.gate == "block") == [
        ("regress", "backend/cart/cart.go"), ("regress", "web/src/cart.js")]
    assert of(r, "regress")[0].related[0]["file"].startswith(("backend/", "web/"))
    write(d, {"backend/cart/cart.go": CART_GO.replace("return t\n}", "return t\n")})
    assert ("syntax", "backend/cart/cart.go") in [(x.kind, x.file) for x in engine.check(d, with_behavior=False)["_diags"]]


@needs_node
def test_review_two_tests_with_one_name_fail_if_either_fails(make):
    t = ("import { test } from 'node:test';\nimport assert from 'node:assert/strict';\nimport { total } from '../src/cart.js';\n"
         "for (const [price, qty, want] of [[100, 20, 1800], [10, 2, 20]]) {\n"
         "  test('total', () => { assert.equal(total([{ name: 'a', price, qty }]), want); });\n}\n")
    d = make({"package.json": PKG_JS, "src/cart.js": CART_JS, "test/cart.test.js": t})
    write(d, {"src/cart.js": CART_JS.replace(*BREAK_JS)})
    assert gates(engine.check(d)) == ["regress"]


@needs_node
@pytest.mark.parametrize("name,script", [("src/cart_test.js", "node --test"), ("src/test-cart.js", "node --test"),
                                         ("spec/cart.js", "node --test spec/")])
def test_review_what_the_runner_runs_as_a_test_is_a_test(make, name, script):
    t = CART_TEST_JS if name.startswith("spec") else CART_TEST_JS.replace("../src/cart.js", "./cart.js")
    d = make({"package.json": PKG_JS.replace("node --test", script), "src/cart.js": CART_JS, name: t})
    write(d, {"src/cart.js": CART_JS.replace(*BREAK_JS), name: t.replace("1800", "1600")})
    r = engine.check(d)
    assert gates(r) == [] and gates(r, "confirm") == ["pinned"]


@needs_node
def test_review_a_base_run_with_tests_that_did_not_load_is_not_kept(make):
    a = ("import { test } from 'node:test';\nimport assert from 'node:assert/strict';\nimport { total } from '../src/cart.js';\n"
         "import dep from 'dep';\ntest('bulk', () => { assert.equal(total([{ name: 'a', price: 100, qty: 20 }]), dep(1800)); });\n")
    b = ("import { test } from 'node:test';\nimport assert from 'node:assert/strict';\nimport { label } from '../src/cart.js';\n"
         "test('label', () => { assert.equal(label({ name: 'pen' }), 'pen'); });\n")
    d = make({"package.json": PKG_JS, ".gitignore": "node_modules/\n", "src/cart.js": CART_JS, "test/a.test.js": a, "test/b.test.js": b})
    write(d, {"src/cart.js": CART_JS + "// touched\n"})
    r = engine.check(d)
    assert gates(r) == [] and any("test/a.test.js" in x.message for x in of(r, "note"))
    write(d, {"node_modules/dep/package.json": '{"name": "dep", "main": "index.js", "type": "module"}',
              "node_modules/dep/index.js": "export default (x) => x;\n", "src/cart.js": CART_JS.replace(*BREAK_JS)})
    assert gates(engine.check(d)) == ["regress"]


@needs_go
def test_review_a_changed_file_the_code_embeds_runs_the_tests(make):
    tpl = 'package cart\n\nimport _ "embed"\n\n//go:embed greeting.tmpl\nvar Greeting string\n'
    tpl_t = 'package cart\n\nimport "testing"\n\nfunc TestGreeting(t *testing.T) {\n\tif Greeting != "hello\\n" {\n\t\tt.Fatalf("got %q", Greeting)\n\t}\n}\n'
    d = make(dict(GO, **{"cart/tpl.go": tpl, "cart/tpl_test.go": tpl_t, "cart/greeting.tmpl": "hello\n"}))
    write(d, {"cart/greeting.tmpl": "goodbye\n"})
    assert gates(engine.check(d)) == ["regress"]
    write(d, {"cart/greeting.tmpl": "hello\n", "README.md": "docs only\n"})
    assert "languages" not in engine.check(d)["stats"]      # prose alone runs nothing


@needs_node
@needs_tsc
def test_review_a_change_that_makes_the_compiler_reject_the_whole_project_blocks(make):
    d = make(TS)
    write(d, {"tsconfig.json": TSCONFIG.replace('"include": ["src"]', '"include": ["lib"]')})
    errs = of(engine.check(d), "compile")
    assert [e.file for e in errs] == ["tsconfig.json"] and ".evc" not in errs[0].message


@needs_go
@needs_node
def test_review_touching_something_that_is_not_the_test_does_not_soften_a_block(make):
    d = make(dict(GO, **JSP, **{"test/README.md": "how to run the tests\n", "cart/doc_test.go": "package cart\n\n// helpers for tests\n"}))
    write(d, {"src/cart.js": CART_JS.replace(*BREAK_JS), "test/README.md": "how to run the tests.\n",
              "cart/cart.go": CART_GO.replace(*BREAK_JS), "cart/doc_test.go": "package cart\n\n// helpers for the tests\n"})
    r = engine.check(d)
    assert gates(r) == ["regress", "regress"] and gates(r, "confirm") == []
    # a helper the package's tests share is another matter
    write(d, {"cart/doc_test.go": "package cart\n\nfunc want() int { return 1600 }\n"})
    assert gates(engine.check(d), "confirm") == ["pinned"]


@needs_node
def test_review_the_edit_hook_stays_quiet_in_a_repository_without_a_commit(tmp_path):
    d = tmp_path / "fresh"
    d.mkdir()
    git(d, "init", "-q", "-b", "main")
    write(d, {"package.json": PKG_JS, "a.js": "export const one = () => 1;\n", "notes.md": "x\n"})
    assert engine.check_file_fast(d, "a.js") == [] and engine.check_file_fast(d, "notes.md") == []


def test_review_a_finding_without_a_line_shows_no_source_line():
    from evc import render
    from evc.model import Diag
    out = render.rich(dict(root=str(ROOT), _diags=[Diag("compile", "README.md", 0, "whole file")], seconds=0,
                           stats=dict(functions=0, compared=0, unchanged=0)))
    assert " | " not in out and "whole file" in out
