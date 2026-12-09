"""Command line.

    evc check              evidence about the uncommitted change (exit 1 if something blocks)
    evc explain <code>     what a finding means, how it was decided, why it blocks or does not
    evc ack <id>           a human confirms an intended change (confirm[...] findings only)
    evc watch              re-check on save; output feeds an editor problem matcher
    evc lsp                language server on stdio
    evc hook post-edit     Claude Code PostToolUse handler
    evc hook stop          Claude Code Stop handler
    evc init --claude --vscode    write the hook / task configuration into this repository
"""
from __future__ import annotations

import argparse
import json
import signal
import sys
from pathlib import Path

from . import behavior, engine, explain as explain_mod, hooks, render, watch as watch_mod
from .gitio import repo_root


def _need_root(start="."):
    root = repo_root(start)
    if root is None:
        sys.exit("evc: git 저장소 안에서 실행해야 한다")
    return root


def cmd_check(a):
    root = _need_root(a.root)
    report = engine.check(root, budget=a.budget, with_behavior=not a.no_behavior)
    if a.json:
        print(json.dumps({k: v for k, v in report.items() if k != "_diags"}, indent=1, ensure_ascii=False))
    elif a.short:
        print(render.text(report))
    else:
        print(render.rich(report, color=sys.stdout.isatty()))
    return 1 if any(d.gate == "block" for d in report["_diags"]) else 0


def cmd_explain(a):
    text = explain_mod.explain(a.code)
    if text is None:
        print(f"evc: {a.code}: 모르는 코드다. 아는 코드: " + ", ".join(f"{c} ({k})" for k, (c, _, _) in explain_mod.CODES.items()))
        return 2
    print(text)
    return 0


def cmd_ack(a):
    root = _need_root()
    last_file = root / ".evc" / "last.json"
    last = json.loads(last_file.read_text()) if last_file.exists() else {}
    sha = last.get("head") or engine.head_sha(root)
    acks = engine.load_acks(root, sha)
    if a.clear:
        acks = {}
    known = {d["id"]: d for d in last.get("diagnostics", [])}
    for i in a.ids:
        d = known.get(i)
        if d is None:
            print(f"evc: {i}: 마지막 검사에 없는 id다. 먼저 evc check 를 실행한다")
        elif d["gate"] != "confirm":
            print(f"evc: {i}: {d['kind']} 은(는) 확인으로 넘길 수 없다. 코드를 고쳐야 한다")
        else:
            acks[i] = d["fingerprint"]          # this finding, with this content, on this HEAD
            print(f"evc: 확인함 {i}  {d['message']}")
    engine.save_acks(root, sha, acks)
    if not a.ids:
        print("확인된 항목:", ", ".join(sorted(acks)) or "(없음)")
    return 0


def _merge_json(path: Path, patch: dict, list_key=None):
    data = json.loads(path.read_text()) if path.exists() else {}
    if list_key is None:
        for event, groups in patch["hooks"].items():
            cur = data.setdefault("hooks", {}).setdefault(event, [])
            if not any("evc hook" in json.dumps(g) for g in cur):
                cur += groups
    else:
        data.setdefault("version", patch["version"])
        cur = data.setdefault(list_key, [])
        if not any(t.get("label") == patch[list_key][0]["label"] for t in cur):
            cur += patch[list_key]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    print("wrote", path)


def cmd_init(a):
    root = _need_root()
    if not (a.claude or a.vscode):
        sys.exit("evc init: --claude 와 --vscode 중 하나 이상을 준다")
    if a.claude:
        _merge_json(root / ".claude" / "settings.json", hooks.CLAUDE_SETTINGS)
    if a.vscode:
        _merge_json(root / ".vscode" / "tasks.json", watch_mod.VSCODE_TASK, list_key="tasks")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="evc", description="inline evidence for code changes")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check")
    p.add_argument("--root", default=".")
    p.add_argument("--budget", type=float, default=60.0, help="seconds per test run")
    p.add_argument("--fast", "--no-behavior", dest="no_behavior", action="store_true",
                   help="only the checks that run no tests (under a second)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--short", action="store_true", help="one line per finding")
    p = sub.add_parser("explain")
    p.add_argument("code", help="a code (E0003) or a kind (regress)")
    p = sub.add_parser("ack")
    p.add_argument("ids", nargs="*")
    p.add_argument("--clear", action="store_true")
    p = sub.add_parser("watch")
    p.add_argument("--budget", type=float, default=60.0)
    p = sub.add_parser("lsp")
    p.add_argument("--budget", type=float, default=60.0)
    p = sub.add_parser("hook")
    p.add_argument("event", choices=["post-edit", "stop"])
    p.add_argument("--budget", type=float, default=60.0)
    p = sub.add_parser("init")
    p.add_argument("--claude", action="store_true")
    p.add_argument("--vscode", action="store_true")
    a = ap.parse_args(argv)

    def cancelled(signum, frame):          # an editor superseding this run, or Ctrl-C: leave no test process behind
        behavior.kill_children()
        sys.exit(130)

    signal.signal(signal.SIGTERM, cancelled)
    signal.signal(signal.SIGINT, cancelled)

    if a.cmd == "check":
        return cmd_check(a)
    if a.cmd == "explain":
        return cmd_explain(a)
    if a.cmd == "ack":
        return cmd_ack(a)
    if a.cmd == "init":
        return cmd_init(a)
    if a.cmd == "watch":
        return watch_mod.watch(_need_root(), budget=a.budget)
    if a.cmd == "lsp":
        from . import lsp
        return lsp.main(budget=a.budget)
    if a.cmd == "hook":
        return hooks.post_edit() if a.event == "post-edit" else hooks.stop(a.budget)


if __name__ == "__main__":
    sys.exit(main() or 0)
