"""End-to-end tests of evc on the demo fixture. Run with a Python >= 3.12 that has pytest:

    python -m pytest tests -q
"""
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evc import engine, hooks, lsp  # noqa: E402


@pytest.fixture()
def demo(tmp_path, monkeypatch):
    d = tmp_path / "demo"
    subprocess.run([sys.executable, str(ROOT / "fixtures" / "make_demo.py"), str(d)], check=True, capture_output=True)
    monkeypatch.setenv("EVC_PYTHON", sys.executable)
    return d


def kinds(report):
    return sorted((d.kind, d.symbol) for d in report["_diags"])


def test_check_reports_each_kind_once(demo):
    report = engine.check(demo, budget=60)
    got = kinds(report)
    assert ("crash", "average_unit_price#raise") in got        # swallowed ZeroDivisionError, no test fails
    assert ("pinned", "total#tests") in got                    # test_total_bulk fails at HEAD's version, and was edited
    assert ("integrity", "test_average") in got                # deleted test
    assert ("changed", "total#changed") in got
    assert ("unverified", "export_csv") in got                 # no pre-change test reaches it
    assert not any(k == "regress" for k, _ in got)
    assert not any(s == "average_unit_price#changed" for _, s in got)   # not reported twice
    assert not any(s == "bulk_rate" for _, s in got)           # new function, but executed through total()


def test_working_tree_is_untouched(demo):
    before = subprocess.run(["git", "-C", str(demo), "status", "--porcelain"], capture_output=True, text=True).stdout
    engine.check(demo, budget=60)
    after = subprocess.run(["git", "-C", str(demo), "status", "--porcelain"], capture_output=True, text=True).stdout
    assert before == after


def test_untouched_failing_test_is_a_regression(demo):
    # Undo the test edit: now the pre-change test fails and nobody touched it.
    subprocess.run(["git", "-C", str(demo), "checkout", "--", "tests/test_core.py"], check=True)
    got = kinds(engine.check(demo, budget=60))
    assert ("regress", "total#tests") in got
    assert not any(k in {"pinned", "integrity"} for k, _ in got)


def test_ack_only_for_confirm_findings(demo):
    report = engine.check(demo, budget=60)
    by_kind = {d.kind: d for d in report["_diags"]}
    engine.save_acks(demo, report["head"], {d.id: d.fingerprint for d in (by_kind["pinned"], by_kind["crash"])})
    got = kinds(engine.check(demo, budget=60))
    assert not any(k == "pinned" for k, _ in got)              # a human may accept an intended change
    assert any(k == "crash" for k, _ in got)                   # but not wave a refutation through


def test_ack_covers_one_finding_on_one_head(demo):
    report = engine.check(demo, budget=60)
    pinned = next(d for d in report["_diags"] if d.kind == "pinned")
    engine.save_acks(demo, report["head"], {pinned.id: "some-other-content"})
    assert any(k == "pinned" for k, _ in kinds(engine.check(demo, budget=60)))   # same place, different finding
    engine.save_acks(demo, "0" * 40, {pinned.id: pinned.fingerprint})
    assert any(k == "pinned" for k, _ in kinds(engine.check(demo, budget=60)))   # given for another HEAD


def test_syntax_error_blocks_and_skips_behaviour(demo):
    (demo / "src/cart/core.py").write_text("def broken(:\n")
    report = engine.check(demo, budget=60)
    assert [d.kind for d in report["_diags"] if d.gate == "block"] == ["syntax"]
    assert report["stats"]["behavior"].startswith("skipped")


def run_hook(fn, payload, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    rc = fn()
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


def test_post_edit_hook(demo, monkeypatch, capsys):
    payload = dict(cwd=str(demo), tool_name="Edit", tool_input=dict(file_path=str(demo / "src/cart/core.py")))
    assert run_hook(hooks.post_edit, payload, monkeypatch, capsys)[0] == 0      # parses, not a test file
    payload["tool_input"]["file_path"] = str(demo / "tests/test_core.py")
    rc, out, err = run_hook(hooks.post_edit, payload, monkeypatch, capsys)
    assert rc == 2 and "test_average" in err                                    # shown to the model at once
    (demo / "src/cart/report.py").write_text("def x(:\n")
    payload["tool_input"]["file_path"] = str(demo / "src/cart/report.py")
    rc, out, err = run_hook(hooks.post_edit, payload, monkeypatch, capsys)
    assert rc == 2 and "syntax" in err


def test_stop_hook_blocks_then_gives_up_then_tells_once(demo, monkeypatch, capsys):
    # As Claude Code calls it: after the first block, every later Stop of the turn has stop_hook_active true.
    for n in range(hooks.MAX_BLOCKS_PER_FINDING):
        payload = dict(cwd=str(demo), session_id="s1", stop_hook_active=n > 0)
        rc, out, _ = run_hook(hooks.stop, payload, monkeypatch, capsys)
        assert rc == 0 and json.loads(out)["decision"] == "block"
        assert "average_unit_price" in json.loads(out)["reason"]
    payload = dict(cwd=str(demo), session_id="s1", stop_hook_active=True)
    rc, out, _ = run_hook(hooks.stop, payload, monkeypatch, capsys)             # 4th time: no block, one last word
    ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert "crash" in ctx and "해결되지 않았다" in ctx
    rc, out, _ = run_hook(hooks.stop, payload, monkeypatch, capsys)             # already told: silence
    assert out.strip() == ""


def test_stop_hook_tells_about_a_test_rewritten_after_a_block(demo, monkeypatch, capsys):
    subprocess.run(["git", "-C", str(demo), "checkout", "--", "tests/test_core.py"], check=True)
    core = demo / "src/cart/core.py"
    core.write_text(core.read_text().replace("    units = sum(item.qty for item in items)\n    return",
                                             "    units = sum(item.qty for item in items)\n    if units == 0:\n        return 0\n    return"))
    payload = dict(cwd=str(demo), session_id="s3", stop_hook_active=False)
    rc, out, _ = run_hook(hooks.stop, payload, monkeypatch, capsys)
    assert "regress" in json.loads(out)["reason"]                               # untouched test fails: block
    tc = demo / "tests/test_core.py"
    tc.write_text(tc.read_text().replace("== 1350", "== 1230"))                 # the agent "fixes" the test
    payload["stop_hook_active"] = True
    rc, out, _ = run_hook(hooks.stop, payload, monkeypatch, capsys)
    assert "pinned" in json.loads(out)["hookSpecificOutput"]["additionalContext"]


def test_stop_hook_forgets_a_finding_that_went_away(demo, monkeypatch, capsys):
    core = demo / "src/cart/core.py"
    broken = core.read_text()
    fixed = broken.replace("    units = sum(item.qty for item in items)\n    return",
                           "    units = sum(item.qty for item in items)\n    if units == 0:\n        return 0\n    return")
    payload = dict(cwd=str(demo), session_id="s4")
    for _ in range(hooks.MAX_BLOCKS_PER_FINDING):
        assert "decision" in json.loads(run_hook(hooks.stop, payload, monkeypatch, capsys)[1])
    core.write_text(fixed)
    run_hook(hooks.stop, payload, monkeypatch, capsys)
    core.write_text(broken)                                                     # it comes back: counts from zero
    out = run_hook(hooks.stop, payload, monkeypatch, capsys)[1]
    assert json.loads(out).get("decision") == "block"


def test_stop_hook_is_silent_on_a_clean_tree(demo, monkeypatch, capsys):
    subprocess.run(["git", "-C", str(demo), "checkout", "--", "."], check=True)
    (demo / "tests/test_bulk.py").unlink()
    rc, out, _ = run_hook(hooks.stop, dict(cwd=str(demo), session_id="s2"), monkeypatch, capsys)
    assert rc == 0 and out.strip() == ""


def test_lsp_publishes_diagnostics(demo):
    def frame(msg):
        body = json.dumps(msg).encode()
        return b"Content-Length: %d\r\n\r\n" % len(body) + body

    uri = (demo / "src/cart/core.py").as_uri()
    stdin = io.BytesIO(
        frame(dict(jsonrpc="2.0", id=1, method="initialize", params=dict(rootUri=demo.as_uri())))
        + frame(dict(jsonrpc="2.0", method="textDocument/didSave", params=dict(textDocument=dict(uri=uri))))
        + frame(dict(jsonrpc="2.0", id=2, method="shutdown")))
    out = io.BytesIO()
    server = lsp.Server(stdin, out, budget=60)
    server.serve()
    import threading, time
    deadline = time.time() + 60
    while time.time() < deadline and b"publishDiagnostics" not in out.getvalue():
        time.sleep(0.2)
    for t in threading.enumerate():
        if t is not threading.current_thread() and t.daemon:
            t.join(timeout=30)
    text = out.getvalue().decode()
    assert '"serverInfo"' in text
    assert "textDocument/publishDiagnostics" in text and "crash" in text and "core.py" in text


def test_failure_after_shared_test_code_changed_is_not_a_block(demo):
    # The change removes a function and fixes the test file's import: every pre-change test in that
    # file fails to collect. They were not "untouched": the file's shared code changed.
    subprocess.run(["git", "-C", str(demo), "checkout", "--", "."], check=True)
    (demo / "tests/test_bulk.py").unlink()
    core = demo / "src/cart/core.py"
    src = core.read_text()
    core.write_text(src[: src.index("def parse_qty")])
    (demo / "src/cart/__init__.py").write_text(
        "from .core import Item, line_total, total, average_unit_price, split_bill\n")
    tc = demo / "tests/test_core.py"
    t = tc.read_text().replace("parse_qty, ", "")
    tc.write_text(t[: t.index("def test_parse_qty")])
    report = engine.check(demo, budget=60)
    assert not [d for d in report["_diags"] if d.gate == "block"], [d.message for d in report["_diags"]]
    assert any(d.kind == "pinned" for d in report["_diags"])


def test_test_ids_match_between_full_and_selected_runs(demo):
    # A second pytest configuration file inside tests/ (rich has one): a run that names test files
    # picks it up and takes tests/ as its root, a full run takes the repository root. Without a
    # pinned root the same test gets two different ids and no recorded call can be matched.
    (demo / "tests/pytest.ini").write_text("[pytest]\n")
    subprocess.run(["git", "-C", str(demo), "add", "tests/pytest.ini"], check=True)
    subprocess.run(["git", "-C", str(demo), "commit", "-q", "-m", "second pytest config", "tests/pytest.ini"], check=True)
    report = engine.check(demo, budget=60)
    assert report["stats"]["compared"] == 2, report["stats"]
    assert ("crash", "average_unit_price#raise") in kinds(report)


def test_one_broken_test_file_does_not_hide_the_others(demo):
    # A pre-change test file that cannot even be imported (here: at HEAD already) must not stop the rest.
    (demo / "tests/test_broken.py").write_text("import module_that_does_not_exist\n\ndef test_x():\n    pass\n")
    subprocess.run(["git", "-C", str(demo), "add", "tests/test_broken.py"], check=True)
    subprocess.run(["git", "-C", str(demo), "commit", "-q", "-m", "broken test file", "tests/test_broken.py"], check=True)
    report = engine.check(demo, budget=60)
    assert report["stats"]["behavior"] == "ran"
    assert ("crash", "average_unit_price#raise") in kinds(report)
    assert not any(k == "regress" for k, _ in kinds(report))


def test_lsp_clears_a_quick_finding_once_the_file_is_fixed(demo):
    server = lsp.Server(io.BytesIO(), io.BytesIO(), budget=60)
    server.set_root(str(demo))
    sent = []
    server.send = sent.append
    bad = demo / "tests/test_report.py"
    good = bad.read_text()
    bad.write_text("def broken(:\n")
    server.publish(engine.check_file_fast(server.root, "tests/test_report.py"), only_file="tests/test_report.py")
    bad.write_text(good)
    server.publish(engine.check_file_fast(server.root, "tests/test_report.py"), only_file="tests/test_report.py")
    mine = [m["params"]["diagnostics"] for m in sent if m["params"]["uri"].endswith("tests/test_report.py")]
    assert [len(x) for x in mine] == [1, 0]


def test_lsp_uses_the_paths_of_a_client_that_came_through_a_symlink(demo):
    link = demo.parent / "link"
    link.symlink_to(demo)
    server = lsp.Server(io.BytesIO(), io.BytesIO())
    server.set_root(str(link))
    assert server.uri("src/cart/core.py") == (link / "src/cart/core.py").as_uri()
    assert server.rel((link / "src/cart/core.py").as_uri()) == "src/cart/core.py"
