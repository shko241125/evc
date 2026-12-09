"""Claude Code hook handlers: where evc steps into an agent's work.

Contract (https://code.claude.com/docs/en/hooks):
  PostToolUse  cannot block (the edit already happened). Exit code 2 shows stderr to the model at once.
  Stop         JSON {"decision": "block", "reason": ...} keeps the agent working;
               hookSpecificOutput.additionalContext hands it facts and lets it continue once.

What evc does with that:
  after each Edit/Write   parse the file; if it is a test file, compare it with HEAD        (< 1 s)
  when the agent stops    full check. "block" findings keep it working, at most 3 times per
                          finding. Everything else, and a block that was given up on, is told to
                          it once, as facts, so that its final message to the human can carry them.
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
    diags = engine.check_file_fast(root, rel, entry="agent")
    if not diags:
        return 0
    lines = ["evc (방금 편집한 파일):", render.for_agent(diags)]
    if any(d.kind == "integrity" for d in diags):
        lines.append("턴이 끝날 때 evc는 변경 전 테스트를 기준으로 동작을 비교한다. "
                     "테스트를 고쳐도 그 비교는 바뀌지 않는다.")
    print("\n".join(lines), file=sys.stderr)
    return 2


def stop(budget: float = 60.0) -> int:
    """Decide, from the findings and from what this session was already told, whether the turn may end.

    State is kept per session. A finding that is gone is forgotten, so if it comes back it counts
    from zero again. Whether Claude Code is already continuing because of a stop hook
    (`stop_hook_active`) plays no part: what was said is tracked here, finding by finding, and a
    finding is either still blocking, still unsaid, or done with.
    """
    data = _input()
    root = _root(data)
    if root is None:
        return 0
    try:
        report = engine.check(root, budget=budget, entry="agent")
    except Exception as e:
        # A check that cannot run must not look like a check that found nothing.
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext":
              f"evc 검사가 오류로 끝나 이 변경을 확인하지 못했다: {e!r}. 사용자에게 이 사실을 알려야 한다."[:900]}},
              ensure_ascii=False))
        return 0
    diags = report["_diags"]
    sfile = engine.state_dir(root) / "hook-state.json"
    try:
        store = json.loads(sfile.read_text())
        sessions = store["sessions"]
    except (OSError, ValueError, KeyError, TypeError):
        sessions = {}
    sid = str(data.get("session_id") or "-")
    state = sessions.get(sid)
    if not state or state.get("head") != report["head"]:
        state = dict(head=report["head"], blocks={}, told=[])
    live = {d.id for d in diags}
    state["blocks"] = {i: n for i, n in state["blocks"].items() if i in live}
    state["told"] = [i for i in state["told"] if i in live]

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
            state["told"] = sorted(set(state["told"]) | {d.id for d in rest})
        out = {"decision": "block", "reason": "\n".join(reason)}
    else:
        news = [d for d in rest + gave_up if d.id not in state["told"]]
        if news:                          # each fact once; the conversation continues one more step
            state["told"] += [d.id for d in news]
            facts = ["evc 가 커밋되지 않은 변경에 대해 확인한 사실 (사용자에게 아직 보고되지 않았다):",
                     render.for_agent(news)]
            if any(d.gate == "confirm" for d in news):
                facts.append("confirm 항목은 제한 단계다. 사람이 풀어야 지나간다: 고치거나, 의도한 것인지 "
                             "사용자에게 확인을 받는다 (사용자가 직접 evc ack <id>). 스스로 풀 수 없다.")
            if gave_up:
                facts.append("error 항목은 여러 번 알렸지만 남아 있다. 해결되지 않았다는 사실을 사용자에게 알려야 한다.")
            out = {"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext": "\n".join(facts)}}
    sessions[sid] = state
    for old in list(sessions)[:-8]:       # keep the few most recent sessions
        del sessions[old]
    sfile.write_text(json.dumps(dict(sessions=sessions)))
    if out:
        print(json.dumps(out, ensure_ascii=False))
    return 0


CLAUDE_SETTINGS = {
    "hooks": {
        "PostToolUse": [{"matcher": "Edit|Write|MultiEdit",
                         "hooks": [{"type": "command", "command": "evc hook post-edit", "timeout": 10}]}],
        "Stop": [{"hooks": [{"type": "command", "command": "evc hook stop", "timeout": 300}]}],
    }
}
