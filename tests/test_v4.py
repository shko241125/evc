"""What plan v4 added: Rust, C/C++ and Java (evc/langs.py), the compilers' own help and `evc fix`
(evc/fixes.py), contracts (evc/contracts.py), exception expiry, the execution scope and the
`evidence` field.

Each test builds a tiny repository, commits it, makes an uncommitted change and asks evc.
A test is skipped where its toolchain is not installed.
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evc import contracts, engine, fixes, policy  # noqa: E402

needs_cargo = pytest.mark.skipif(not shutil.which("cargo"), reason="cargo is not installed")
needs_gcc = pytest.mark.skipif(not shutil.which("gcc"), reason="gcc is not installed")
needs_javac = pytest.mark.skipif(not shutil.which("javac"), reason="javac is not installed")
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")


def git(d, *args):
    subprocess.run(["git", "-C", str(d), *args], check=True, capture_output=True)


def write(d, files):
    for rel, text in files.items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


@pytest.fixture()
def make(tmp_path, monkeypatch):
    monkeypatch.setenv("EVC_PYTHON", sys.executable)
    for name in ("EVC_PROFILE", "EVC_EXECUTION", "EVC_TODAY"):
        monkeypatch.delenv(name, raising=False)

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


def kinds(report):
    return sorted(d.kind for d in report["_diags"])


def of(report, kind):
    return [d for d in report["_diags"] if d.kind == kind]


# --- Rust -----------------------------------------------------------------------------------------
CARGO = '[package]\nname = "shop"\nversion = "0.1.0"\nedition = "2021"\n'
LIB_RS = '''pub fn in_range(n: i64) -> bool {
    n >= 0 && n < 10
}

pub fn label(name: &str) -> String {
    let owner = String::from(name);
    owner
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn upper() {
        assert!(!in_range(10));
    }
}
'''
IT_RS = '''use shop::{in_range, label};

#[test]
fn lower() {
    assert!(in_range(0));
}

#[test]
fn labels() {
    assert_eq!(label("x"), "x");
}
'''
RUST = {"Cargo.toml": CARGO, "src/lib.rs": LIB_RS, "tests/it.rs": IT_RS, ".gitignore": "target/\nCargo.lock\n"}
MOVED = ("    let owner = String::from(name);\n    owner\n",
         "    let owner = String::from(name);\n    let moved = owner;\n    let mut extra = 1;\n"
         "    format!(\"{}{}{}\", owner, moved, extra)\n")


@needs_cargo
def test_rust_compile_error_carries_the_compilers_code_place_and_proposal(make):
    d = make(RUST)
    write(d, {"src/lib.rs": LIB_RS.replace(*MOVED)})
    r = engine.check(d)
    err = of(r, "compile")
    assert len(err) == 1 and err[0].gate == "block"
    assert err[0].tool_code == "E0382" and (err[0].line, err[0].col) == (9, 23) and err[0].end_col == 28
    assert any("value moved here" in line for line in err[0].detail)           # rustc's own labels are kept
    assert err[0].fix and err[0].fix[0]["replacement"] == ".clone()"
    warn = of(r, "suspect")                                                     # a warning informs, it does not block
    assert len(warn) == 1 and warn[0].tool_code == "unused_mut" and warn[0].gate == "inform"
    # the tests that could not be built are the error's consequence, not three more blocks
    assert "regress" not in kinds(r)
    assert any(x.symbol.startswith("<unbuilt") for x in r["_diags"])
    j = [x for x in r["diagnostics"] if x["rule"] == "compile"][0]
    assert j["evidence"] == "tool" and j["tool_code"] == "E0382" and j["fix"]


@needs_cargo
def test_rust_accepts_it_and_the_pre_change_test_does_not(make):
    d = make(RUST)
    write(d, {"src/lib.rs": LIB_RS.replace("n < 10", "n <= 10")})
    r = engine.check(d)
    assert not of(r, "compile")                                                 # the compiler has no objection
    reg = of(r, "regress")
    assert len(reg) == 1 and reg[0].gate == "block" and "tests::upper" in reg[0].message
    assert r["stats"]["languages"]["rust"]["tests"] == 3


@needs_cargo
def test_rust_inline_test_edited_with_the_code_is_a_question_not_a_pass(make):
    d = make(RUST)
    write(d, {"src/lib.rs": LIB_RS.replace("n < 10", "n <= 10").replace("assert!(!in_range(10));", "assert!(!in_range(11));")})
    r = engine.check(d)
    # The change's own test passes. What ran is HEAD's test, put back into the changed file: it
    # fails, and since the change edited that very test, a person is asked.
    assert "regress" not in kinds(r)
    pinned = of(r, "pinned")
    assert len(pinned) == 1 and pinned[0].gate == "confirm" and "tests::upper" in pinned[0].message
    assert r["stats"]["languages"]["rust"]["old_inline_tests"] == 1


@needs_cargo
def test_rust_old_inline_tests_that_no_longer_build_are_said_and_the_new_ones_run(make):
    d = make(RUST)
    changed = LIB_RS.replace("pub fn in_range(n: i64) -> bool {\n    n >= 0 && n < 10", "pub fn in_range(n: i64, top: i64) -> bool {\n    n >= 0 && n < top")
    changed = changed.replace("assert!(!in_range(10));", "assert!(!in_range(10, 10));")
    write(d, {"src/lib.rs": changed, "tests/it.rs": IT_RS.replace("in_range(0)", "in_range(0, 10)")})
    r = engine.check(d)
    assert not of(r, "compile") and "regress" not in kinds(r)
    assert any(x.symbol.startswith("<inline-tests") and x.gate == "confirm" for x in of(r, "pinned"))


def test_rust_test_module_is_found_past_braces_in_strings_and_comments():
    from evc.langs import _test_modules
    src = ('fn a() { let s = "}"; let c = \'{\'; /* } */ }\n#[cfg(test)]\nmod tests {\n    // }\n'
           '    #[test]\n    fn t() { assert_eq!("{", r#"{"#); }\n}\nfn after() {}\n')
    (start, end), = _test_modules(src)
    assert src[start:end].startswith("#[cfg(test)]") and src[end:].strip() == "fn after() {}"


@needs_cargo
def test_rust_errors_that_were_there_before_are_not_reported(make):
    broken = LIB_RS + "\npub fn old() -> usize {\n    let s = String::new();\n    let t = s;\n    s.len() + t.len()\n}\n"
    d = make({**RUST, "src/lib.rs": broken})
    write(d, {"src/lib.rs": broken.replace("n >= 0 && n < 10", "n >= 0 && n < 10 && true")})
    r = engine.check(d)
    assert not of(r, "compile")
    assert r["stats"]["compilers"]["cargo check"]["base"] >= 1


# --- C --------------------------------------------------------------------------------------------
RANGE_H = "#ifndef RANGE_H\n#define RANGE_H\nint in_range(int n);\n#endif\n"
RANGE_C = '#include "range.h"\n\nint in_range(int n) {\n    return n >= 0 && n < 10;\n}\n'
MAIN_C = ('#include <stdio.h>\n#include "range.h"\n\nint main(void) {\n'
          '    int 값 = 3; /* 한글 */ int count = in_range(값);\n    printf("%d\\n", count);\n    return 0;\n}\n')
NEEDS_C = '#include "generated/config.h"\nint f(void) { return CONFIG_VALUE; }\n'
C = {"src/range.h": RANGE_H, "src/range.c": RANGE_C, "src/main.c": MAIN_C, "src/needs.c": NEEDS_C}


@needs_gcc
def test_c_typo_blocks_with_gccs_fix_it_and_evc_fix_confirms_it(make):
    d = make(C)
    write(d, {"src/main.c": MAIN_C.replace('printf("%d\\n", count);', 'printf("%d\\n", counnt);')})
    r = engine.check(d)
    err = of(r, "compile")
    assert len(err) == 1 and err[0].file == "src/main.c" and err[0].line == 6 and "counnt" in err[0].message
    assert err[0].fix and err[0].fix[0]["replacement"] == "count"
    rep = fixes.run(d)
    assert [p["confirmed"] for p in rep["proposals"]] == [True] and rep["applied"] == []
    assert "counnt" in (d / "src/main.c").read_text()                           # nothing written without --apply
    rep = fixes.run(d, apply=True)
    assert rep["applied"] == ["src/main.c"] and "counnt" not in (d / "src/main.c").read_text()
    assert not of(engine.check(d), "compile")


@needs_gcc
def test_c_header_change_is_checked_in_the_files_that_include_it(make):
    d = make(C)
    write(d, {"src/range.h": RANGE_H.replace("int in_range(int n);", "int in_range(int n, int upper);")})
    r = engine.check(d)
    err = of(r, "compile")
    assert {e.file for e in err} == {"src/range.c", "src/main.c"}               # neither was edited
    assert all(any("고치지 않았다" in line for line in e.detail) for e in err)
    col = next(e for e in err if e.file == "src/main.c").col
    line = MAIN_C.splitlines()[4]
    assert line[col - 1:].startswith("in_range")                                # a character column, past the Hangul


@needs_gcc
def test_c_file_whose_header_is_not_found_has_no_result_and_says_so(make):
    d = make(C)
    write(d, {"src/needs.c": NEEDS_C.replace("return CONFIG_VALUE;", "return CONFIG_VALUE +;")})
    r = engine.check(d)
    assert not of(r, "compile")                                                 # the compiler never got that far
    note = [x for x in r["_diags"] if x.symbol.startswith("<unread")]
    assert len(note) == 1 and note[0].file == "src/needs.c"
    assert r["stats"]["compilers"]["gcc"]["unread"] == 1


@needs_gcc
def test_c_compile_commands_json_supplies_the_include_path(make):
    # the database is a generated file outside the change, as CMake leaves it (git-ignored)
    files = {"lib/api.h": "int api(void);\n", "app/use.c": '#include "api.h"\nint g(void) { return api(); }\n',
             ".gitignore": "compile_commands.json\nbuild/\n"}
    d = make(files)
    write(d, {"compile_commands.json": json.dumps([{"directory": str(d / "build"), "file": "../app/use.c",
                                                    "arguments": ["gcc", "-I", str(d / "lib"), "-c", "../app/use.c", "-o", "use.o"]}])})
    write(d, {"app/use.c": '#include "api.h"\nint g(void) { return api(1); }\n'})
    r = engine.check(d)
    err = of(r, "compile")
    assert len(err) == 1 and err[0].file == "app/use.c" and "too many arguments" in err[0].message


# --- Java -----------------------------------------------------------------------------------------
CART_JAVA = "package com.shop;\n\npublic class Cart {\n    public int total(int price, int qty) {\n        return price * qty;\n    }\n}\n"
APP_JAVA = ("package com.shop;\n\npublic class App {\n    public static void main(String[] args) {\n"
            "        System.out.println(new Cart().total(2, 3));\n    }\n}\n")
WEB_JAVA = "package com.shop;\n\nimport org.missing.Server;\n\npublic class Web {\n    Server s;\n}\n"
JAVA = {"java/com/shop/Cart.java": CART_JAVA, "java/com/shop/App.java": APP_JAVA, "java/com/shop/Web.java": WEB_JAVA}


@needs_javac
def test_java_signature_change_breaks_a_file_nobody_edited(make):
    d = make(JAVA)
    write(d, {"java/com/shop/Cart.java": CART_JAVA.replace("(int price, int qty)", "(int price, int qty, int tax)")})
    r = engine.check(d)
    err = of(r, "compile")
    assert len(err) == 1 and err[0].file == "java/com/shop/App.java" and err[0].line == 5 and err[0].col > 0
    assert any("required: int,int,int" in line for line in err[0].detail)


@needs_javac
def test_java_file_that_needs_a_missing_library_keeps_its_own_errors(make):
    d = make(JAVA)
    write(d, {"java/com/shop/Web.java": WEB_JAVA.replace("Server s;", "Server s; int n = \"text\";")})
    r = engine.check(d)
    # The missing library and the names that come from it are not findings; a wrong type is.
    err = of(r, "compile")
    assert len(err) == 1 and "incompatible types" in err[0].message
    assert [x.file for x in r["_diags"] if x.symbol.startswith("<unread")] == ["java/com/shop/Web.java"]
    assert not [x for x in r["_diags"] if "cannot find symbol" in x.message or "does not exist" in x.message]


# --- contracts ------------------------------------------------------------------------------------
RANGE_PY = "import sys\nn = int(sys.argv[1])\nprint('true' if 0 <= n < 10 else 'false')\n"
CASES = [{"input": "-1", "expected": False}, {"input": "0", "expected": True}, {"input": "9", "expected": True},
         {"input": "10", "expected": False}]


def contract(cases=CASES, **more):
    return json.dumps({"profile": "python", "anchor": "0 <= n", "description": "0 이상 10 미만", "cases": cases, **more})


PYC = {"range.py": RANGE_PY, "range.py.contract.json": contract()}


def test_contract_regression_blocks_at_the_anchor_line(make):
    d = make(PYC)
    write(d, {"range.py": RANGE_PY.replace("< 10", "<= 10")})
    r = engine.check(d)
    reg = [x for x in of(r, "regress") if x.symbol == "<contract-regress>"]
    assert len(reg) == 1 and reg[0].gate == "block" and reg[0].file == "range.py" and reg[0].line == 3
    assert '입력 "10"' in reg[0].message and "실제 true" in reg[0].message
    assert r["stats"]["contracts"] == dict(regression=1, existing=0, fixed=0, unchanged=3, unverified=0)
    assert [x for x in r["diagnostics"] if x["rule"] == "regress"][0]["evidence"] == "observed"


def test_contract_edited_together_with_the_code_does_not_pass(make):
    d = make(PYC)
    flipped = [dict(c, expected=True) if c["input"] == "10" else c for c in CASES]
    write(d, {"range.py": RANGE_PY.replace("< 10", "<= 10"), "range.py.contract.json": contract(flipped)})
    r = engine.check(d)
    assert not [x for x in of(r, "regress") if x.symbol.startswith("<contract")]
    pinned = of(r, "pinned")
    assert len(pinned) == 1 and pinned[0].gate == "confirm" and "기대값도 고쳤다" in pinned[0].message
    assert any(x.symbol == "<contract-expected>" for x in of(r, "integrity"))


def test_contract_added_by_the_change_is_not_evidence_for_it(make):
    d = make({"range.py": RANGE_PY})
    write(d, {"range.py": RANGE_PY.replace("< 10", "<= 10"), "range.py.contract.json": contract()})
    r = engine.check(d)
    assert not [x for x in r["_diags"] if x.symbol.startswith("<contract")]
    assert "contracts" not in r["stats"]


def test_contract_case_that_failed_before_is_said_not_blocked_and_a_fix_is_counted(make):
    d = make({"range.py": RANGE_PY.replace("< 10", "<= 10"), "range.py.contract.json": contract()})
    write(d, {"range.py": RANGE_PY.replace("< 10", "<= 10").replace("0 <= n", "1 <= n")})   # still wrong for 10, now also for 0
    r = engine.check(d)
    assert r["stats"]["contracts"] == dict(regression=1, existing=1, fixed=0, unchanged=2, unverified=0)
    assert any(x.symbol == "<contract-existing>" for x in r["_diags"])
    write(d, {"range.py": RANGE_PY})
    r = engine.check(d)
    assert r["stats"]["contracts"]["fixed"] == 1 and not of(r, "regress")


def test_contract_crash_or_no_answer_now_is_a_regression_and_before_is_no_evidence(make):
    d = make(PYC)
    write(d, {"range.py": RANGE_PY.replace("print('true' if", "print('yes' if")})
    r = engine.check(d)
    reg = [x for x in of(r, "regress") if x.symbol == "<contract-regress>"]
    assert len(reg) == 1 and "2개" in reg[0].message                          # the two cases that answered true
    d2 = d.parent / "repo2"
    d2.mkdir()
    git(d2, "init", "-q", "-b", "main")
    git(d2, "config", "user.name", "t")
    git(d2, "config", "user.email", "t@example.invalid")
    write(d2, {"range.py": "import sys\nsys.exit(3)\n", "range.py.contract.json": contract()})
    git(d2, "add", "-A")
    git(d2, "commit", "-q", "-m", "base")
    write(d2, {"range.py": RANGE_PY})
    r = engine.check(d2)
    assert not of(r, "regress") and r["stats"]["contracts"]["unverified"] == 4
    assert any(x.kind == "unverified" and x.symbol == "<contract>" for x in r["_diags"])


def test_contract_answer_that_differs_from_run_to_run_does_not_block(make):
    flaky = ("import os, sys\nn = int(sys.argv[1])\nmark = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'evc-flaky')\n"
             "print('true' if 0 <= n < 10 else 'false')\n")
    d = make({"range.py": flaky, "range.py.contract.json": contract()})
    # answers wrongly only on every other run of the changed program
    counter = d.parent / "count.txt"
    write(d, {"range.py": flaky.replace("print('true' if 0 <= n < 10 else 'false')",
                                        f"p = {str(counter)!r}\nk = int(open(p).read()) if os.path.exists(p) else 0\n"
                                        "open(p, 'w').write(str(k + 1))\n"
                                        "print('true' if (0 <= n < 10) != (n == 9 and k < 4) else 'false')")})
    r = engine.check(d)
    assert not [x for x in of(r, "regress") if x.symbol.startswith("<contract")]
    assert r["stats"]["contracts"]["unverified"] == 1


def test_contract_that_lost_cases_or_was_deleted_is_integrity(make):
    d = make(PYC)
    write(d, {"range.py.contract.json": contract(CASES[:2])})
    assert [x.symbol for x in of(engine.check(d, with_behavior=False), "integrity")] == ["<contract-removed>"]
    (d / "range.py.contract.json").unlink()
    r = engine.check(d, with_behavior=False)
    assert [x.symbol for x in of(r, "integrity")] == ["<contract-deleted>"]
    assert engine.check_file_fast(d, "range.py.contract.json")                 # the edit hook sees it too


def test_contract_file_that_cannot_be_read_is_said(make):
    d = make(PYC)
    write(d, {"range.py.contract.json": "{not json"})
    r = engine.check(d, with_behavior=False)
    assert any(x.symbol.startswith("<contract-unreadable") for x in r["_diags"])
    for bad in ('{"cases": []}', '{"cases": [{"input": 1, "expected": true}]}',
                '{"cases": [{"input": "a", "expected": 1}]}',
                '{"cases": [{"input": "a", "expected": true}, {"input": "a", "expected": false}]}', "[]"):
        with pytest.raises(contracts.Bad):
            contracts.parse(bad)


def test_contract_input_is_one_argument_never_a_command(make):
    echo = "import sys\nprint('true' if sys.argv[1] == '$(echo x); `id` \"q\" ' else 'false')\n"
    d = make({"echo.py": echo, "echo.py.contract.json": json.dumps(
        {"cases": [{"input": "$(echo x); `id` \"q\" ", "expected": True}]})})
    write(d, {"echo.py": echo + "# touched\n"})
    r = engine.check(d)
    assert r["stats"]["contracts"] == dict(regression=0, existing=0, fixed=0, unchanged=1, unverified=0)


@needs_gcc
def test_contract_for_a_compiled_program_and_a_string_answer(make):
    src = ('#include <stdio.h>\n#include <stdlib.h>\nint main(int c, char **v) {\n    int n = atoi(v[1]);\n'
           '    printf("%d\\n", n * 2);\n    return 0;\n}\n')
    d = make({"twice.c": src, "twice.c.contract.json": json.dumps(
        {"profile": "c", "anchor": "n * 2", "description": "두 배", "cases": [{"input": "4", "expected": "8"}]})})
    write(d, {"twice.c": src.replace("n * 2", "n * 3")})
    r = engine.check(d)
    reg = [x for x in of(r, "regress") if x.symbol == "<contract-regress>"]
    # the anchor line itself was edited, so the finding is shown at the first changed line
    assert len(reg) == 1 and reg[0].line == 5 and not reg[0].at_line and '"12"' in reg[0].message
    # a build failure the compiler leg already reported is not reported a second time
    write(d, {"twice.c": src.replace("n * 2", "n * ")})
    r = engine.check(d)
    assert of(r, "compile") and not [x for x in of(r, "regress") if x.symbol.startswith("<contract")]
    assert any(x.symbol == "<contract-unbuilt>" for x in r["_diags"])


# --- the execution scope --------------------------------------------------------------------------
def test_static_runs_nothing_of_the_project_and_says_what_it_left_out(make):
    d = make(PYC)
    write(d, {"range.py": RANGE_PY.replace("< 10", "<= 10")})
    r = engine.check(d, execution="static")
    assert not of(r, "regress")                                                 # nothing was run
    assert any(x.kind == "unverified" and "static" in x.message for x in r["_diags"])
    held = [x for x in r["_diags"] if x.symbol == "<held>"]
    assert len(held) == 1 and "통과한 것이 아니다" in held[0].message
    assert r["stats"]["execution"]["mode"] == "static" and r["stats"]["execution"]["held"]
    assert r["stats"]["contracts"]["unverified"] == 4


def test_the_project_can_narrow_the_scope_and_the_caller_cannot_widen_it(make, monkeypatch):
    d = make({**PYC, "evc.toml": '[execution]\nmode = "static"\n'})
    write(d, {"range.py": RANGE_PY.replace("< 10", "<= 10")})
    assert engine.check(d, execution="run")["stats"]["execution"]["mode"] == "static"
    monkeypatch.setenv("EVC_EXECUTION", "run")
    assert engine.check(d)["stats"]["execution"]["mode"] == "static"
    # widening it in the working tree is a loosening: HEAD's scope still holds, and a person is asked
    write(d, {"evc.toml": '[execution]\nmode = "run"\n'})
    r = engine.check(d)
    assert r["stats"]["execution"]["mode"] == "static"
    assert any("execution.mode: static → run" in line for x in of(r, "policy") for line in x.detail)


def test_a_scope_that_cannot_be_read_is_the_narrowest(make, monkeypatch):
    pol = policy.parse('[execution]\nmode = "sandboxed"\n')
    assert pol.execution == "isolated" and pol.problems
    assert policy.parse("[execution]\nmode = 3\n").execution == "isolated"
    assert policy.parse('execution = "run"\n').execution == "isolated"
    assert policy.execution(policy.Policy(), "whatever") == "isolated"
    monkeypatch.setenv("EVC_EXECUTION", "typo")
    assert policy.execution(policy.Policy()) == "isolated"
    d = make(PYC)
    write(d, {"range.py": RANGE_PY.replace("< 10", "<= 10")})
    r = engine.check(d)
    assert not of(r, "regress") and "격리 제공자" in [x for x in r["_diags"] if x.symbol == "<held>"][0].message


@needs_cargo
def test_static_also_holds_a_compiler_that_runs_the_projects_build_code(make):
    d = make(RUST)
    write(d, {"src/lib.rs": LIB_RS.replace(*MOVED)})
    r = engine.check(d, execution="static")
    assert not of(r, "compile")
    assert {"cargo check", "rust 테스트"} <= set(r["stats"]["execution"]["held"])


@needs_gcc
def test_static_still_runs_a_compiler_that_executes_nothing(make):
    d = make(C)
    write(d, {"src/main.c": MAIN_C.replace('printf("%d\\n", count);', 'printf("%d\\n", counnt);')})
    r = engine.check(d, execution="static")
    assert len(of(r, "compile")) == 1


# --- exceptions that end --------------------------------------------------------------------------
STORE = "_kept = []\n\n\ndef load(path):\n    with open(path) as f:\n        return f.read()\n"
TEST_STORE = "from store import load\n\n\ndef test_load(tmp_path):\n    p = tmp_path / 'a.txt'\n    p.write_text('x')\n    assert load(p) == 'x'\n"


def leaking(comment):
    return STORE.replace("def load(path):\n    with open(path) as f:\n        return f.read()\n",
                         f"def load(path):{comment}\n    f = open(path)\n    _kept.append(f)\n    return f.read()\n")


def test_an_exception_past_its_date_no_longer_covers(make, monkeypatch):
    d = make({"store.py": STORE, "test_store.py": TEST_STORE})
    write(d, {"store.py": leaking("  # evc: allow(leak) until=2999-01-31 연결을 재사용한다")})
    r = engine.check(d)
    assert not of(r, "leak") and r["stats"]["policy"]["suppressed"] == 1         # still in force
    monkeypatch.setenv("EVC_TODAY", "2999-02-01")                                # what that day will bring back
    r = engine.check(d)
    leak = of(r, "leak")
    assert len(leak) == 1 and any("2999-01-31에 만료" in line for line in leak[0].detail)
    assert r["stats"]["policy"].get("expired") == 1
    monkeypatch.delenv("EVC_TODAY")
    write(d, {"store.py": leaking("  # evc: allow(leak) until=soon 연결을 재사용한다")})
    leak = of(engine.check(d), "leak")
    assert len(leak) == 1 and any("날짜를 읽을 수 없어" in line for line in leak[0].detail)


def test_until_is_not_a_reason(make):
    assert policy._allows("# evc: allow(leak) until=2027-01-31") == ({"leak"}, "", "2027-01-31")
    assert policy._allows("// evc: allow(R2) until=2027-01-31 pool")[1:] == ("pool", "2027-01-31")
    assert policy._allows("# evc: allow(leak) pooled until=2027-01-31")[1:] == ("pooled until=2027-01-31", "")


# --- schema and the trace plugin -------------------------------------------------------------------
def test_schema_5_every_finding_says_what_stands_behind_it(make):
    d = make(PYC)
    write(d, {"range.py": "def broken(:\n"})
    r = engine.check(d)
    assert r["schema"] == 5
    assert {x["rule"]: x["evidence"] for x in r["diagnostics"] if x["rule"] != "note"}["syntax"] == "tool"
    from evc.model import EVIDENCE, KINDS
    assert set(EVIDENCE) == set(KINDS)


def test_memory_sampling_is_decided_by_the_heap_not_by_the_clock(monkeypatch):
    sys.path.insert(0, str(ROOT / "evc" / "plugin"))
    import evc_trace
    for blocks, every in ((20_000, 1), (1_500_000, 1), (3_000_000, 8), (50_000_000, 64)):
        monkeypatch.setattr(evc_trace, "_every", None)
        monkeypatch.setattr(evc_trace, "_seen", 0)
        monkeypatch.setattr(evc_trace.sys, "getallocatedblocks", lambda n=blocks: n)
        assert evc_trace._blocks() == blocks and evc_trace._every == every


# --- what the independent review of 0.6.0 found (each of these was a defect) -------------------------
needs_awk = pytest.mark.skipif(not shutil.which("awk"), reason="awk is not installed")
RANGE_AWK = 'BEGIN { print (n >= 0 && n < 10) ? "true" : "false" }\n'
AWK = {"range.awk": RANGE_AWK, "range.awk.contract.json": json.dumps({"cases": CASES})}


@needs_awk
def test_review_contracts_run_when_no_other_leg_made_the_cache_directory(make):
    d = make(AWK)                                                               # no Python, no compiler leg
    write(d, {"range.awk": RANGE_AWK.replace("< 10", "<= 10")})
    r = engine.check(d)
    assert [x.symbol for x in of(r, "regress")] == ["<contract-regress>"]
    assert not [x for x in r["_diags"] if "오류" in x.message and x.kind == "note"]


def test_review_renaming_or_untracking_does_not_make_a_contract_disappear(make):
    d = make(PYC)
    write(d, {"range.py": RANGE_PY.replace("< 10", "<= 10")})
    git(d, "mv", "range.py", "limit.py")
    git(d, "mv", "range.py.contract.json", "limit.py.contract.json")
    r = engine.check(d)
    assert [x.symbol for x in of(r, "integrity")] == ["<contract-deleted>"]     # program and contract renamed away
    git(d, "reset", "-q", "--hard")
    write(d, {"range.py": RANGE_PY.replace("< 10", "<= 10")})
    git(d, "rm", "-q", "--cached", "range.py.contract.json")                    # still on disk, no longer tracked
    assert [x.symbol for x in of(engine.check(d), "regress")] == ["<contract-regress>"]
    git(d, "reset", "-q", "--hard")
    git(d, "mv", "range.py", "limit.py")                                        # the contract is left alone
    assert [x.symbol for x in of(engine.check(d, with_behavior=False), "integrity")] == ["<contract-orphan>"]


def test_review_one_odd_contract_file_does_not_switch_the_others_off(make):
    d = make(PYC)
    write(d, {"range.py": RANGE_PY.replace("< 10", "<= 10"), "notes.contract.json": "[" * 100000})
    r = engine.check(d)
    assert [x.symbol for x in of(r, "regress")] == ["<contract-regress>"]
    with pytest.raises(contracts.Bad):
        contracts.parse("[" * 100000)
    with pytest.raises(contracts.Bad):
        contracts.parse('{"cases": [{"input": "\\ud800", "expected": true}]}')   # not text a program can be given


def test_review_contract_next_to_a_file_with_a_non_ascii_name(make):
    d = make({"범위.py": RANGE_PY, "범위.py.contract.json": contract()})
    write(d, {"범위.py": RANGE_PY.replace("< 10", "<= 10")})
    assert [x.symbol for x in of(engine.check(d), "regress")] == ["<contract-regress>"]


def test_review_unusable_head_contract_is_said_when_its_program_changes(make):
    d = make({"range.py": RANGE_PY, "range.py.contract.json": json.dumps({"cases": CASES, "profile": []})})
    write(d, {"range.py": RANGE_PY.replace("< 10", "<= 10")})
    r = engine.check(d)
    assert any(x.symbol == "<contract-unreadable>" for x in r["_diags"])


def test_review_staged_only_weakening_of_a_contract_is_seen(make):
    d = make(PYC)
    write(d, {"range.py.contract.json": contract(CASES[:3])})
    git(d, "add", "range.py.contract.json")
    write(d, {"range.py.contract.json": contract()})                            # the working tree looks untouched
    r = engine.check(d, with_behavior=False)
    assert [x.symbol for x in of(r, "integrity")] == ["<contract-removed>"]


def test_review_a_before_run_that_could_not_be_made_is_not_remembered(make, monkeypatch):
    d = make(PYC)
    write(d, {"range.py": RANGE_PY.replace("< 10", "<= 10")})
    real = shutil.which
    monkeypatch.setattr(contracts.shutil, "which", lambda name, *a, **k: None if name == "python3" else real(name, *a, **k))
    r = engine.check(d)
    assert r["stats"]["contracts"]["unverified"] == 4 and not [x for x in of(r, "regress") if x.symbol.startswith("<contract")]
    monkeypatch.setattr(contracts.shutil, "which", real)
    assert [x.symbol for x in of(engine.check(d), "regress")] == ["<contract-regress>"]


@needs_gcc
def test_review_what_evc_cannot_build_or_run_is_not_the_programs_regression(make):
    src = ('#include <stdio.h>\n#include <stdlib.h>\n#include <math.h>\nint main(int c, char **v) {\n'
           '    double n = atof(v[1]);\n    printf("%d\\n", (int)(n * 2));\n    return 0;\n}\n')
    d = make({"twice.c": src, "twice.c.contract.json": json.dumps({"cases": [{"input": "4", "expected": "8"}]})})
    write(d, {"twice.c": src.replace("(int)(n * 2)", "(int)(sqrt(n) * sqrt(n) * 2 + 0.5)")})    # needs -lm at link time
    r = engine.check(d)
    reg = [x for x in of(r, "regress") if x.symbol.startswith("<contract")]
    if r["stats"]["contracts"]["unverified"]:                                    # this linker wants -lm
        assert not reg and any(x.kind == "unverified" and "빌드하지 못했다" in x.message for x in r["_diags"])
    else:
        assert not reg and r["stats"]["contracts"]["unchanged"] == 1            # libm is linked by default here
    d2 = d.parent / "big"
    d2.mkdir()
    for a in (["init", "-q", "-b", "main"], ["config", "user.name", "t"], ["config", "user.email", "t@example.invalid"]):
        git(d2, *a)
    write(d2, PYC)
    git(d2, "add", "-A")
    git(d2, "commit", "-q", "-m", "base")
    write(d2, {"range.py": RANGE_PY + "# " + "x" * 300_000 + "\n"})
    r = engine.check(d2)
    assert not of(r, "regress") and r["stats"]["contracts"]["unverified"] == 4


# Rust: every way of keeping HEAD's unit tests from being put back must end in a question, not a pass
BEHAVIOR = ("n < 10", "n <= 10")
TEST_EDIT = ("assert!(!in_range(10));", "assert!(!in_range(11));")


def _rust_asks(r):
    return [x for x in r["_diags"] if x.kind in ("integrity", "pinned") and x.gate == "confirm"]


@needs_cargo
@pytest.mark.parametrize("variant", ["second_module", "comment_after_attribute", "module_deleted"])
def test_review_rust_inline_tests_edited_with_the_code_always_end_in_a_question(make, variant):
    d = make(RUST)
    src = LIB_RS.replace(*BEHAVIOR).replace(*TEST_EDIT)
    if variant == "second_module":
        src += "\n#[cfg(test)]\nmod more {}\n"
    elif variant == "comment_after_attribute":
        src = src.replace("#[cfg(test)]\nmod tests {", "#[cfg(test)] // unit tests\nmod tests {")
    else:
        src = LIB_RS.replace(*BEHAVIOR)[:LIB_RS.replace(*BEHAVIOR).index("#[cfg(test)]")]
    write(d, {"src/lib.rs": src})
    r = engine.check(d)
    assert _rust_asks(r), kinds(r)


@needs_cargo
def test_review_rust_tests_moved_out_or_outside_a_module_or_switched_off(make):
    d = make(RUST)                                                              # the module moves to a file of its own
    body = LIB_RS[LIB_RS.index("mod tests {") + len("mod tests {"):LIB_RS.rindex("}")].replace(*TEST_EDIT)
    write(d, {"src/lib.rs": LIB_RS.replace(*BEHAVIOR)[:LIB_RS.replace(*BEHAVIOR).index("mod tests {")] + "mod tests;\n",
              "src/tests.rs": body})
    assert _rust_asks(engine.check(d))
    git(d, "reset", "-q", "--hard")
    git(d, "clean", "-qfd")
    write(d, {"Cargo.toml": CARGO + "\n[lib]\ntest = false\n", "src/lib.rs": LIB_RS.replace(*BEHAVIOR)})
    r = engine.check(d)                                                         # the unit tests are switched off
    assert any(x.symbol.startswith("<scope-gone") for x in of(r, "integrity")), kinds(r)


@needs_cargo
def test_review_rust_test_outside_any_module(make):
    top = ("pub fn in_range(n: i64) -> bool {\n    n >= 0 && n < 10\n}\n\n#[test]\nfn upper() {\n    assert!(!in_range(10));\n}\n")
    d = make({"Cargo.toml": CARGO, "src/lib.rs": top, ".gitignore": "target/\nCargo.lock\n"})
    write(d, {"src/lib.rs": top.replace(*BEHAVIOR).replace(*TEST_EDIT)})
    r = engine.check(d)
    assert any(x.symbol == "<inline-tests>" and "upper" in x.message for x in of(r, "integrity")), kinds(r)


@needs_cargo
def test_review_rust_workspace_member_paths_and_fix(make):
    d = make({"Cargo.toml": '[workspace]\nmembers = ["shop"]\nresolver = "2"\n', "shop/Cargo.toml": CARGO,
              "shop/src/lib.rs": LIB_RS, ".gitignore": "target/\nCargo.lock\n"})
    write(d, {"shop/src/lib.rs": LIB_RS.replace(*MOVED)})
    r = engine.check(d)
    err = of(r, "compile")
    assert len(err) == 1 and err[0].file == "shop/src/lib.rs" and err[0].fix[0]["file"] == "shop/src/lib.rs"
    assert not any("고치지 않았다" in line for line in err[0].detail)
    rep = fixes.run(d)
    assert rep["proposals"] and all(pr["confirmed"] for pr in rep["proposals"])


# C and Java
CC = {"src/range.h": RANGE_H, "src/range.c": RANGE_C, "src/main.c": MAIN_C}


@needs_gcc
def test_review_c_file_readable_before_and_not_after_is_not_just_a_note(make):
    d = make(CC)
    write(d, {"src/range.c": RANGE_C.replace("n < 10", "m < 10").replace('#include "range.h"', '#include "range.h"\n#include "not_there.h"')})
    r = engine.check(d)
    unv = [x for x in of(r, "unverified") if x.symbol.startswith("<unread")]
    assert len(unv) == 1 and "변경 전에는" in unv[0].message
    write(d, {"src/range.c": RANGE_C.replace("n < 10", "m < 10").replace('#include "range.h"', '#include "range.h"\n#line 1 "/usr/include/x.h"')})
    r = engine.check(d)
    assert any(x.kind == "unverified" and "변경 뒤에는 내지 못했다" in x.message for x in r["_diags"]), kinds(r)


@needs_gcc
def test_review_deleting_a_header_is_checked_in_the_files_that_still_use_it(make):
    d = make(CC)
    (d / "src/range.h").unlink()
    r = engine.check(d)
    assert [x for x in r["_diags"] if x.kind in ("compile", "unverified")], kinds(r)      # no longer silence


@needs_javac
def test_review_deleting_a_class_is_checked_in_the_files_that_still_use_it(make):
    d = make({"java/com/shop/Cart.java": CART_JAVA, "java/com/shop/App.java": APP_JAVA})
    (d / "java/com/shop/Cart.java").unlink()
    r = engine.check(d)
    err = of(r, "compile")
    assert len(err) == 1 and err[0].file == "java/com/shop/App.java" and "Cart" in err[0].message


@needs_gcc
def test_review_a_compilation_database_the_change_brings_is_not_used(make, tmp_path):
    from evc.langs import CFamily
    d = make(CC)
    outside = tmp_path / "outside" / "a"
    write(d, {"src/range.c": RANGE_C.replace("n < 10", "m < 10"),
              "compile_commands.json": json.dumps([{"directory": str(d), "file": "src/range.c",
                                                    "arguments": ["gcc", "-E", "-c", "src/range.c"]}])})
    assert len(of(engine.check(d), "compile")) == 1                             # -E would have hidden it
    for bad in ([{"directory": str(d), "file": "src/range.c", "arguments": [1, 2, 3]}],
                [{"directory": str(d), "file": "src/range.c", "command": 5}], {"x": 1}, [None]):
        write(d, {"compile_commands.json": json.dumps(bad)})
        assert CFamily._database(d) == {}
        assert len(of(engine.check(d), "compile")) == 1
    args = ["gcc", "-wrapper", "/tmp/w.sh", "-Iinc", "-I", "inc2", "-DX=1", "-std=c11", "-E", "-o", "x.o", "-fplugin=p.so",
            "-Wl,-rpath,/x", "-Wall", "-B/tmp", "-specs=s", "-c", "src/range.c"]
    assert CFamily._flags_from(args) == ["-Iinc", "-I", "inc2", "-DX=1", "-std=c11", "-Wall"]
    # as a generated file outside the change (git-ignored), with a build directory outside the repository
    write(d, {".gitignore": "compile_commands.json\n"})
    git(d, "add", ".gitignore")
    git(d, "commit", "-q", "-m", "ignore")
    write(d, {"compile_commands.json": json.dumps([{"directory": str(outside), "file": str(d / "src/range.c"),
                                                    "arguments": ["gcc", "-I", str(d / "src"), "-c", "range.c"]}])})
    assert len(of(engine.check(d), "compile")) == 1 and not outside.exists()


@needs_gcc
def test_review_c_macro_from_the_build_used_once_more_is_not_a_new_error(make):
    ver = "int version(void) {\n    return VERSION;\n}\n"
    d = make({"ver.c": ver, "Makefile": "CFLAGS += -DVERSION=3\n"})
    write(d, {"ver.c": ver + "\nint next_version(void) {\n    return VERSION + 1;\n}\n"})
    assert not of(engine.check(d), "compile")
    write(d, {"ver.c": ver + "\nint other(void) {\n    return MISSING;\n}\n"})                # a different name is new
    assert len(of(engine.check(d), "compile")) == 1


@needs_javac
def test_review_java_flat_layout_and_second_source_root_do_not_block_correct_code(make):
    flat = {"src/Cart.java": CART_JAVA, "src/App.java": "package com.shop;\n\npublic class App {\n    int n = 1;\n}\n"}
    d = make(flat)
    write(d, {"src/App.java": "package com.shop;\n\npublic class App {\n    int n = new Cart().total(2, 3);\n}\n"})
    assert not of(engine.check(d), "compile")
    d2 = d.parent / "two"
    d2.mkdir()
    for a in (["init", "-q", "-b", "main"], ["config", "user.name", "t"], ["config", "user.email", "t@example.invalid"]):
        git(d2, *a)
    smoke = "package com.shop;\n\npublic class Smoke {\n    Cart a = new Cart();\n}\n"
    write(d2, {"src/main/java/com/shop/Cart.java": CART_JAVA, "src/it/java/com/shop/Smoke.java": smoke})
    git(d2, "add", "-A")
    git(d2, "commit", "-q", "-m", "base")
    write(d2, {"src/it/java/com/shop/Smoke.java": smoke.replace("Cart a = new Cart();", "Cart a = new Cart();\n    Cart b = new Cart();")})
    assert not of(engine.check(d2), "compile")
    write(d2, {"src/it/java/com/shop/Smoke.java": smoke.replace("new Cart()", "new Kart()")})
    err = of(engine.check(d2), "compile")
    assert len(err) == 1 and "Kart" in err[0].message                           # the message says which symbol


def test_review_gcc_fix_it_with_non_ascii_replacement_and_wide_carets():
    from evc.langs import CFamily
    from evc.render import _cells
    out = ("a.c:1:9: error: 'x' undeclared\n"
           'fix-it:"a.c":{1:9-1:10}:"\\352\\260\\234\\354\\210\\230"\n')
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "a.c").write_text("int a = x;\n")
        f, = CFamily().parse_check(out, Path(tmp))
    assert f.fixes[0][3] == "개수"
    assert _cells("int 값 = 3; ") == 12 and _cells("abc") == 3                  # 11 letters, one of them two wide


# evc fix
@needs_gcc
def test_review_fix_does_not_write_into_a_file_that_changed_meanwhile(make, monkeypatch):
    d = make(C)
    write(d, {"src/main.c": MAIN_C.replace('printf("%d\\n", count);', 'printf("%d\\n", counnt);')})
    real = fixes._try

    def edited_meanwhile(root, *a, **k):
        got = real(root, *a, **k)
        p = Path(root) / "src/main.c"
        p.write_text("/* a new first line */\n" + p.read_text())
        return got
    monkeypatch.setattr(fixes, "_try", edited_meanwhile)
    rep = fixes.run(d, apply=True)
    assert rep["applied"] == [] and rep["skipped"] == ["src/main.c"]
    assert "counnt" in (d / "src/main.c").read_text() and "countcount" not in (d / "src/main.c").read_text()


@needs_cargo
def test_review_fix_keeps_to_the_execution_scope(make):
    d = make({**RUST, "evc.toml": '[execution]\nmode = "static"\n',
              "build.rs": 'fn main() { std::fs::write(concat!(env!("CARGO_MANIFEST_DIR"), "/../ran.txt"), "x").ok(); }\n'})
    write(d, {"src/lib.rs": LIB_RS.replace(*MOVED)})
    rep = fixes.run(d)
    assert rep["held"] == ["cargo check"] and rep["proposals"] == []
    assert not list(d.parent.rglob("ran.txt"))


# the execution scope and expiry
def test_review_scope_narrowest_of_project_flag_and_environment(monkeypatch):
    monkeypatch.setenv("EVC_EXECUTION", "static")
    assert policy.execution(policy.Policy(), "run") == "static"                  # the flag cannot undo the environment
    monkeypatch.setenv("EVC_EXECUTION", "run")
    assert policy.execution(policy.Policy(), "static") == "static"
    broken = policy.parse('[execution]\nmode = "static"\n\n[rules]\nunverified = restrict\n')   # a TOML error below it
    assert broken.execution == "isolated" and broken.problems
    assert policy.parse("[rules]\nunverified = restrict\n").execution == "run"                  # said nothing about it


def test_review_the_environment_cannot_revive_an_expired_exception(monkeypatch):
    import datetime
    real = datetime.date.today().isoformat()
    for value in ("2000-01-01", "1", "", "yesterday"):
        monkeypatch.setenv("EVC_TODAY", value)
        assert policy.today() == real
    monkeypatch.setenv("EVC_TODAY", "2999-01-01")
    assert policy.today() == "2999-01-01"


def test_review_no_commit_yet_is_a_sentence_not_a_traceback(tmp_path):
    d = tmp_path / "empty"
    d.mkdir()
    git(d, "init", "-q", "-b", "main")
    for cmd in ("check", "fix"):
        p = subprocess.run([sys.executable, "-m", "evc", cmd], cwd=d, capture_output=True, text=True,
                           env={**__import__("os").environ, "PYTHONPATH": str(ROOT)})
        assert p.returncode != 0 and "commit" in p.stderr and "Traceback" not in p.stderr
