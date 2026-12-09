"""Levels, profiles, exceptions and the rule that a change cannot loosen its own rules (evc/policy.py)."""
import io
import json
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evc import cli, engine, hooks, policy  # noqa: E402

CALC = '''def add(a, b):
    return a + b


def sub(a, b):
    return a - b


def spare(a):
    return a
'''
TEST_CALC = '''from calc import add, sub


def test_add():
    assert add(1, 2) == 3


def test_sub():
    assert sub(3, 1) == 2
'''
BROKEN = CALC.replace("return a + b", "return a + b + 1")            # test_add fails: regress
UNRUN = CALC.replace("    return a\n", "    return a or 0\n")          # spare is never run: unverified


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


def gates(report):
    return sorted((x.kind, x.gate) for x in report["_diags"] if x.kind != "note")


BASE = {"calc.py": CALC, "test_calc.py": TEST_CALC}


def test_without_a_policy_file_nothing_changes(make):
    d = make(BASE)
    write(d, {"calc.py": BROKEN})
    r = engine.check(d)
    assert ("regress", "block") in gates(r)
    j = next(x for x in r["diagnostics"] if x["kind"] == "regress")
    assert (j["level"], j["actions"], j["rule"]) == ("enforce", ["fix"], "regress")
    assert r["stats"]["policy"]["source"].startswith("기본값")


def test_the_committed_policy_sets_the_level(make):
    d = make(dict(BASE, **{"evc.toml": '[rules]\nregress = "advise"\nunverified = "restrict"\n'}))
    write(d, {"calc.py": BROKEN.replace("    return a\n", "    return a or 0\n")})
    r = engine.check(d)
    assert ("regress", "inform") in gates(r) and ("unverified", "confirm") in gates(r)
    assert cli.main(["check", "--root", str(d), "--short"]) == 0                 # nothing blocks any more
    j = next(x for x in r["diagnostics"] if x["kind"] == "unverified")
    assert j["actions"] == ["fix", "ask_human"] and "evc ack" not in j["help"]


def test_who_is_working_decides_the_profile_and_asking_can_only_tighten(make):
    d = make(dict(BASE, **{"evc.toml": '[profile.agent]\nunverified = "enforce"\n[profile.human]\nunverified = "off"\n'}))
    write(d, {"calc.py": UNRUN})
    assert gates(engine.check(d)) == []                                              # a person: off
    assert gates(engine.check(d, entry="agent")) == [("unverified", "block")]       # a hook: an agent
    assert gates(engine.check(d, profile="agent")) == [("unverified", "block")]     # a person asking for more
    assert gates(engine.check(d, entry="agent", profile="human")) == [("unverified", "block")]   # an agent asking for less


def test_a_change_cannot_loosen_the_rules_it_is_judged_by(make):
    d = make(BASE)
    write(d, {"calc.py": BROKEN, "evc.toml": '[rules]\nregress = "off"\n'})
    r = engine.check(d)
    assert ("regress", "block") in gates(r) and ("policy", "confirm") in gates(r)
    pol = next(x for x in r["_diags"] if x.kind == "policy")
    assert any("regress" in line for line in pol.detail) and pol.file == "evc.toml"
    # committed, it applies
    git(d, "add", "evc.toml")
    git(d, "commit", "-q", "-m", "policy")
    assert [k for k, _ in gates(engine.check(d))] == ["changed"]                 # the regression is no longer reported


def test_tightening_in_the_working_tree_is_no_finding_and_not_yet_in_force(make):
    d = make(BASE)
    write(d, {"calc.py": UNRUN, "evc.toml": '[rules]\nunverified = "enforce"\n'})
    r = engine.check(d)
    assert gates(r) == [("unverified", "inform")]
    assert any("commit한 뒤부터" in x.message for x in r["_diags"] if x.kind == "note")


def test_removing_a_stricter_path_rule_and_raising_a_threshold_are_loosening(make):
    strict = '[[override]]\npaths = ["core/**"]\nunverified = "enforce"\n\n[resources]\nmemory_growth = { ratio = 1.5, bytes = 1000 }\n'
    d = make(dict(BASE, **{"evc.toml": strict}))
    write(d, {"evc.toml": '[resources]\nmemory_growth = { ratio = 1.5, bytes = 5000000 }\n'})
    pol = next(x for x in engine.check(d, with_behavior=False)["_diags"] if x.kind == "policy")
    assert any("core/**" in line for line in pol.detail) and any("memory_growth.bytes" in line for line in pol.detail)


def test_levels_can_differ_by_path(make):
    files = {"evc.toml": '[[override]]\npaths = ["legacy/**"]\nunverified = "off"\n',
             "legacy/old.py": "def spare(a):\n    return a\n", "core/new.py": "def spare(a):\n    return a\n",
             "test_x.py": "def test_x():\n    assert True\n"}
    d = make(files)
    write(d, {"legacy/old.py": "def spare(a):\n    return a or 0\n", "core/new.py": "def spare(a):\n    return a or 0\n"})
    r = engine.check(d)
    assert [x.file for x in r["_diags"] if x.kind == "unverified"] == ["core/new.py"]
    assert r["stats"]["policy"]["off"] == 1


def test_an_exception_in_the_code_lifts_a_finding_and_a_new_one_is_a_finding(make):
    kept = CALC.replace("def spare(a):", "def spare(a):  # evc: allow(unverified) covered by the nightly suite")
    d = make(dict(BASE, **{"calc.py": kept}))
    write(d, {"calc.py": kept.replace("    return a\n", "    return a or 0\n")})
    r = engine.check(d)
    assert gates(r) == [] and r["stats"]["policy"]["suppressed"] == 1          # the exception was already committed

    d2 = d.parent / "repo2"
    d2.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.name", "t"], ["config", "user.email", "t@example.invalid"]):
        git(d2, *args)
    write(d2, BASE)
    git(d2, "add", "-A")
    git(d2, "commit", "-q", "-m", "base")
    write(d2, {"calc.py": kept.replace("    return a\n", "    return a or 0\n")})
    r = engine.check(d2)
    assert gates(r) == [("policy", "confirm")]                                   # the same exception, brought by the change
    assert "allow(unverified)" in r["_diags"][0].message


def test_nothing_lifts_an_enforced_finding_and_an_exception_needs_a_reason(make):
    d = make(BASE)
    write(d, {"calc.py": BROKEN.replace("def add(a, b):", "def add(a, b):  # evc: allow(regress) trust me")
              .replace("def spare(a):", "def spare(a):  # evc: allow(unverified)").replace("    return a\n", "    return a or 0\n")})
    r = engine.check(d)
    assert ("regress", "block") in gates(r) and ("unverified", "inform") in gates(r)
    msgs = [x.message for x in r["_diags"] if x.kind == "policy"]
    assert len(msgs) == 2 and any("이유 없는" in m for m in msgs)


def test_the_policy_rule_itself_cannot_be_switched_off_and_typos_are_reported(make):
    d = make(dict(BASE, **{"evc.toml": '[rules]\npolicy = "off"\nregres = "advise"\nR1 = "enforce"\nleak = "loud"\n'}))
    write(d, {"calc.py": UNRUN.replace("def spare(a):", "def spare(a):  # evc: allow(unverified) later")})
    r = engine.check(d)
    assert gates(r) == [("policy", "confirm")]
    notes = " ".join(x.message for x in r["_diags"] if x.kind == "note")
    assert "regres" in notes and "아직 구현되지 않은" in notes and "loud" in notes
    assert policy.at_head(d).level("policy", "", "human") == "restrict"


def test_evc_rules_shows_levels_and_counts(make):
    d = make(dict(BASE, **{"evc.toml": '[profile.agent]\nunverified = "restrict"\n'}))
    write(d, {"calc.py": UNRUN})
    engine.check(d, entry="agent")
    out = io.StringIO()
    import os
    cwd = os.getcwd()
    os.chdir(d)
    try:
        with redirect_stdout(out):
            cli.main(["rules", "--stats"])
            cli.main(["explain", "R2"])
    finally:
        os.chdir(cwd)
    text = out.getvalue()
    row = next(line for line in text.splitlines() if line.startswith("unverified"))
    assert row.split()[2:5] == ["advise", "restrict", "advise"] and row.split()[5] == "1"
    assert "leak (R2)" in text and "C0003 (leak)" in text


def test_the_stop_hook_judges_as_an_agent(make, monkeypatch, capsys):
    d = make(dict(BASE, **{"evc.toml": '[profile.agent]\nunverified = "enforce"\n'}))
    write(d, {"calc.py": UNRUN})
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(dict(cwd=str(d), session_id="s1"))))
    hooks.stop()
    out = json.loads(capsys.readouterr().out)
    assert out["decision"] == "block" and "강제" in out["reason"]
    assert cli.main(["check", "--root", str(d), "--short"]) == 0                 # the same change, asked by a person


def test_text_that_only_looks_like_an_exception_comment_is_not_one(make):
    src = CALC.replace("def spare(a):\n    return a\n", 'def spare(a):\n    return a or "# evc: allow(unverified) not a comment"\n')
    d = make(dict(BASE, **{"calc.py": CALC, "web.js": "export const s = 1;\n", "package.json": "{}\n"}))
    write(d, {"calc.py": src, "web.js": 'export const s = "// evc: allow(regress) in a string";\n'})
    r = engine.check(d)
    assert gates(r) == [("unverified", "inform")]            # nothing lifted, and no `policy` finding either


# --- found by an independent review before release (CHANGELOG, 0.5.0) -------------------------------
def test_review_a_policy_file_of_the_wrong_shape_cannot_stop_the_check(make, monkeypatch, capsys):
    d = make(BASE)
    for text in ("rules = 3\n", "profile = [1]\n", 'override = "x"\n[resources]\nmemory_growth = 7\n', "\x00\x01"):
        write(d, {"calc.py": BROKEN, "evc.toml": text})
        r = engine.check(d)
        assert ("regress", "block") in gates(r), text
        assert any("evc.toml" in x.message for x in r["_diags"] if x.kind in ("note", "policy")), text
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(dict(cwd=str(d), session_id="s1"))))
    hooks.stop()
    assert json.loads(capsys.readouterr().out)["decision"] == "block"
    git(d, "add", "evc.toml")
    git(d, "commit", "-q", "-m", "bad policy")                              # committed, it is still only a note
    assert ("regress", "block") in gates(engine.check(d))


def test_review_a_lax_path_rule_does_not_soften_a_finding_about_the_whole_change(make):
    files = {"evc.toml": '[[override]]\npaths = ["legacy/**"]\nregress = "advise"\n', "legacy/__init__.py": "", "core/__init__.py": "",
             "legacy/old.py": "def old(a):\n    return a\n", "core/rates.py": "def rate():\n    return 2\n",
             "test_price.py": "from core.rates import rate\nfrom legacy.old import old\n\n\ndef test_price():\n    assert old(rate()) == 2\n"}
    d = make(files)
    write(d, {"legacy/old.py": "def old(a):\n    return a + 0\n", "core/rates.py": "def rate():\n    return 3\n"})
    r = engine.check(d)
    assert [g for k, g in gates(r) if k == "regress"] == ["block"], gates(r)


def test_review_loosening_through_path_rules_is_seen_without_sampling_paths(make):
    d = make(BASE)
    for text in ('[[override]]\npaths = ["[a-z]*"]\nregress = "off"\n',
                 '[[override]]\npaths = ["*"]\nregress = "off"\n[[override]]\npaths = ["x"]\nregress = "enforce"\n'):
        write(d, {"calc.py": BROKEN, "evc.toml": text})
        assert sorted(g for k, g in gates(engine.check(d)) if k in ("regress", "policy")) == ["block", "confirm"], text


def test_review_a_heading_in_a_readme_is_not_an_exception_comment(make):
    d = make(dict(BASE, **{"README.md": "# notes\n", "calc.py": "LIMIT = 1\n\n\n" + CALC}))
    write(d, {"README.md": "# evc: allow(pinned, regress) heading\n", "calc.py": "LIMIT = 2\n\n\n" + CALC.replace("return a + b", "return a + b + LIMIT"),
              "test_calc.py": TEST_CALC.replace("== 3", "== 5")})
    r = engine.check(d)
    assert ("pinned", "confirm") in gates(r) and r["stats"]["policy"]["suppressed"] == 0


def test_review_an_exception_covers_the_code_it_was_written_for(make):
    kept = CALC.replace("def spare(a):", "def spare(a):  # evc: allow(unverified) covered by the nightly suite")
    d = make(dict(BASE, **{"calc.py": kept + "\n\ndef other(a):\n    return a\n"}))
    # the same comment, copied onto another function
    write(d, {"calc.py": kept + "\n\ndef other(a):  # evc: allow(unverified) covered by the nightly suite\n    return a or 0\n"})
    assert [k for k, _ in gates(engine.check(d))] == ["policy"]
    # other code moved under the existing comment
    write(d, {"calc.py": kept.replace("def spare(a):  #", "def brand_new(a):  #").replace("    return a\n", "    return a or 0\n")
              + "\n\ndef other(a):\n    return a\n"})
    assert "policy" in [k for k, _ in gates(engine.check(d))]


def test_review_git_attributes_cannot_hide_a_new_exception_and_two_copies_are_two_findings(make):
    d = make(dict(BASE, **{".gitattributes": "*.py -diff\n"}))
    two = CALC.replace("def spare(a):", "def spare(a):  # evc: allow(unverified) later").replace("    return a\n", "    return a or 0\n")
    two += "\n\ndef more(a):  # evc: allow(unverified) later\n    return a or 1\n"
    write(d, {"calc.py": two})
    found = [x for x in engine.check(d)["_diags"] if x.kind == "policy"]
    assert len(found) == 2 and found[0].id != found[1].id


def test_review_a_loosening_that_is_only_staged_is_reported(make):
    d = make(dict(BASE, **{"evc.toml": '[rules]\nunverified = "enforce"\n'}))
    write(d, {"evc.toml": '[rules]\nunverified = "off"\n'})
    git(d, "add", "evc.toml")
    write(d, {"evc.toml": '[rules]\nunverified = "enforce"\n', "calc.py": UNRUN})      # the working tree put back
    assert sorted(gates(engine.check(d))) == [("policy", "confirm"), ("unverified", "block")]


def test_review_broken_bookkeeping_files_do_not_stop_anything(make):
    d = make(BASE)
    write(d, {"calc.py": BROKEN})
    engine.check(d)
    for text in ("[]", '{"seen": 3}', '{"seen": {"regress": 5}}', "not json"):
        (d / ".evc" / "history.json").write_text(text)
        assert ("regress", "block") in gates(engine.check(d)), text
        import os
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with redirect_stdout(io.StringIO()):
                assert cli.main(["rules", "--stats"]) == 0
        finally:
            os.chdir(cwd)


def test_review_a_renamed_file_keeps_its_exceptions_and_a_typo_is_not_a_loosening(make):
    kept = CALC.replace("def spare(a):", "def spare(a):  # evc: allow(unverified) covered by the nightly suite")
    d = make(dict(BASE, **{"helpers.py": kept, "evc.toml": '[rules]\nunverified = "advise"\n'}))
    git(d, "mv", "helpers.py", "tools.py")
    write(d, {"evc.toml": '[rules]\nunverified = "restrict"\nleek = "enforce"\n[Rules]\nx = 1\n'})
    r = engine.check(d, with_behavior=False)
    assert "policy" not in [k for k, _ in gates(r)]
    notes = " ".join(x.message for x in r["_diags"] if x.kind == "note")
    assert "leek" in notes and "[Rules]" in notes


def test_review_every_loosened_entry_counts_towards_what_is_acknowledged(make):
    d = make(BASE)
    def fp(text):
        write(d, {"evc.toml": text})
        return next(x for x in engine.check(d, with_behavior=False)["_diags"] if x.kind == "policy").id
    lowered = "".join(f'{k} = "off"\n' for k in ("syntax", "compile", "regress", "crash", "leak", "pinned"))
    assert fp("[rules]\n" + lowered) != fp("[rules]\n" + lowered + 'integrity = "off"\n')
