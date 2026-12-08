"""Claude Code hook handlers: where evc steps into an agent's work.

Contract (https://code.claude.com/docs/en/hooks):
  PostToolUse  cannot block (the edit already happened). Exit code 2 shows stderr to the model at once.
  Stop         JSON {"decision": "block", "reason": ...} keeps the agent working;
               hookSpecificOutput.additionalContext hands it facts and lets it continue once.

What evc does with that:
  after each Edit/Write   parse the file; if it is a test file, compare it with HEAD        (< 1 s)
  when the agent stops    full check. "block" findings keep it working, at most 3 times per
                          finding. Everything else is told to it once, as facts, so that its
                          final message to the human can carry them.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from . import engine, render
from .gitio import repo_root

MAX_BLOCKS_PER_FINDING = 3


def _input():
    try:
        return json.load(sys.stdin)
    except ValueError:
        return {}


def _root(data):
    return repo_root(data.get("cwd") or ".")


def post_edit() -> int:
    data = _input()
    root = _root(data)
    path = (data.get("tool_input") or {}).get("file_path")
    if root is None or not path:
        return 0
    try:
        rel = str(Path(path).resolve().relative_to(root.resolve()))
    except ValueError:
        return 0
    diags = engine.check_file_fast(root, rel)
    if not diags:
        return 0
    lines = ["evc (방금 편집한 파일):", render.for_agent(diags)]
    if any(d.kind == "integrity" for d in diags):
        lines.append("턴이 끝날 때 evc는 변경 전 테스트를 기준으로 동작을 비교한다. "
                     "테스트를 고쳐도 그 비교는 바뀌지 않는다.")
    print("\n".join(lines), file=sys.stderr)
    return 2


def stop(budget: float = 90.0) -> int:
    data = _input()
    root = _root(data)
    if root is None:
        return 0
    report = engine.check(root, budget=budget)
    diags = report["_diags"]
    sdir = engine.state_dir(root)
    sfile = sdir / "hook-state.json"
    try:
        state = json.loads(sfile.read_text())
    except (OSError, ValueError):
        state = {}
    if state.get("session") != data.get("session_id") or state.get("head") != report["head"]:
        state = dict(session=data.get("session_id"), head=report["head"], blocks={}, told=[])

    blocking = [d for d in diags if d.gate == "block" and state["blocks"].get(d.id, 0) < MAX_BLOCKS_PER_FINDING]
    gave_up = [d for d in diags if d.gate == "block" and d not in blocking]
    rest = [d for d in diags if d.gate != "block" and d.kind != "note"]
    out = None
    if blocking:
        for d in blocking:
            state["blocks"][d.id] = state["blocks"].get(d.id, 0) + 1
        reason = ["evc: 이 변경에는 해석이 필요 없는 반증이 있다.", render.for_agent(blocking)]
        if rest:
            reason += ["그 밖에 확인된 사실:", render.for_agent(rest, 2500)]
        out = {"decision": "block", "reason": "\n".join(reason)}
    else:
        news = [d for d in rest + gave_up if d.id not in state["told"]]
        # Tell each fact once. stop_hook_active means we are already inside a continuation.
        if news and not data.get("stop_hook_active"):
            state["told"] += [d.id for d in news]
            facts = ["evc 가 커밋되지 않은 변경에 대해 확인한 사실 (사용자에게 아직 보고되지 않았다):",
                     render.for_agent(news)]
            if any(d.gate == "confirm" for d in news):
                facts.append("confirm 항목은 변경 전 테스트가 고정하던 동작이 바뀐 경우다. "
                             "의도한 변경인지는 사용자만 확정할 수 있다 (evc ack <id>).")
            out = {"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext": "\n".join(facts)}}
    sfile.write_text(json.dumps(state))
    if out:
        print(json.dumps(out, ensure_ascii=False))
    return 0


CLAUDE_SETTINGS = {
    "hooks": {
        "PostToolUse": [{"matcher": "Edit|Write|MultiEdit",
                         "hooks": [{"type": "command", "command": "evc hook post-edit", "timeout": 10}]}],
        "Stop": [{"hooks": [{"type": "command", "command": "evc hook stop", "timeout": 240}]}],
    }
}
