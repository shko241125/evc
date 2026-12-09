"""Turn a report into text for people, for editors and for agents."""
from __future__ import annotations

from pathlib import Path

from .explain import CODES, advice as advice_for
from .model import Diag

LABEL = {"syntax": "error[syntax]", "compile": "error[compile]", "regress": "error[regress]", "crash": "error[crash]",
         "pinned": "confirm[pinned]", "integrity": "confirm[integrity]",
         "changed": "changed", "unverified": "unverified", "suspect": "suspect", "note": "note",
         "leak": "leak", "growth": "growth", "policy": "policy"}
WORD = {"block": "error", "confirm": "confirm", "inform": ""}
MAY = {"confirm": "  [제한: 고치거나 사용자에게 넘긴다. 스스로 풀 수 없다]", "block": "  [강제: 고쳐야 한다]", "inform": ""}


def label(d: Diag) -> str:
    """`error[regress]`, `confirm[leak]`, `changed`: the gate a finding has now, then its kind."""
    return f"{WORD[d.gate]}[{d.kind}]" if WORD[d.gate] else d.kind


HEAD_WORD = {"block": "error", "confirm": "confirm", "inform": "info"}
COLOR = {"block": "31", "confirm": "33", "inform": "36"}


def _source_line(root, d: Diag):
    if d.line < 1:
        return None
    try:
        line = (Path(root) / d.file).read_text(errors="replace").splitlines()[d.line - 1].rstrip().expandtabs(4)
    except (OSError, IndexError):
        return None
    return line if len(line) <= 160 else line[:157] + "..."


def rich(report, color=False) -> str:
    """One finding the way a compiler prints an error: what, where, the line itself, the evidence,
    what to do about it."""
    def paint(s, code):
        return f"\033[1;{code}m{s}\033[0m" if color else s

    out = []
    for d in report["_diags"]:
        code, label, _ = CODES[d.kind]
        gate = d.gate
        advice = advice_for(d.kind, gate, d.id)
        out.append(f"{paint(f'{HEAD_WORD[gate]}[{code}]', COLOR[gate])}: {d.message}")
        src = _source_line(report["root"], d) if d.kind != "note" and d.at_line else None
        gutter = " " * len(str(d.line))
        out.append(f"{gutter}--> {d.file}:{d.line}")
        if src is not None and src.strip():
            lead = len(src) - len(src.lstrip())
            out += [f"{gutter} |", f"{d.line} | {src}",
                    f"{gutter} | {' ' * lead}{paint('^' * max(1, len(src.strip())), COLOR[gate])} {label}".rstrip()]
        if d.detail or d.related:
            out.append(f"{gutter} |")
        out += [f"{gutter} = {x}" for x in d.detail]
        out += [f"{gutter} = 참조: {r['file']}:{r['line']}  {r['message']}" for r in d.related]
        if advice:
            out.append(f"{gutter} = help: {advice}")
        if d.kind != "note":
            out.append(f"{gutter} = {d.kind} · id {d.id} · 설명: evc explain {code}")
        out.append("")
    out.append(_summary(report))
    return "\n".join(out)


def _summary(report) -> str:
    diags: list[Diag] = report["_diags"]
    st = report["stats"]
    blocks = sum(d.gate == "block" for d in diags)
    confirms = sum(d.gate == "confirm" for d in diags)
    informs = sum(d.gate == "inform" for d in diags)
    head = "FAIL" if blocks else ("CONFIRM" if confirms else "ok")
    parts = [f"evc: {head}. 차단 {blocks}, 확인 필요 {confirms}, 참고 {informs}."]
    if st["functions"]:
        parts.append(f"변경 함수 {st['functions']}개 중 동작 비교 {st['compared']}개 (결과 같음 {st['unchanged']}개).")
    for tool, c in (st.get("compilers") or {}).items():
        parts.append(f"{tool}: 새 오류 {c['new']}건 (변경 전부터 {c['base']}건).")
    for name, l in (st.get("languages") or {}).items():
        if "tests" in l:
            parts.append(f"{name}: 변경 전 테스트 {l['tests']}개 중 실패 {l.get('failing', 0)}개.")
    parts.append(f"{report['seconds']}초")
    s = " ".join(parts)
    if confirms:
        s += "\n     의도한 변경이면 사람이 직접: evc ack <id>"
    return s


def text(report, verbose=True) -> str:
    diags: list[Diag] = report["_diags"]
    st = report["stats"]
    lines = []
    for d in diags:
        lines.append(f"{label(d)} {d.file}:{d.line}  {d.message}  ({d.id})")
        if verbose:
            lines += [f"    {x}" for x in d.detail]
    blocks = sum(d.gate == "block" for d in diags)
    confirms = sum(d.gate == "confirm" for d in diags)
    informs = sum(d.gate == "inform" for d in diags)
    head = "FAIL" if blocks else ("CONFIRM" if confirms else "ok")
    lines.append(f"evc: {head}. 차단 {blocks}, 확인 필요 {confirms}, 참고 {informs}. "
                 f"변경 함수 {st['functions']}개 중 동작 비교 {st['compared']}개 (결과 같음 {st['unchanged']}개). "
                 f"{report['seconds']}초")
    if confirms:
        lines.append("     의도한 변경이면 사람이 직접: evc ack <id>")
    return "\n".join(lines)


def problem_lines(report) -> list[str]:
    """One line per finding, in the shape a VS Code problem matcher (and most editors' errorformat) reads."""
    sev = {"error": "error", "warning": "warning", "info": "info", "hint": "info"}
    out = []
    for d in report["_diags"]:
        msg = d.message + ("  | " + " | ".join(d.detail[:2]) if d.detail else "")
        out.append(f"{d.file}:{d.line}:1: {sev[d.severity]}: {msg} [evc.{d.kind} {d.id}]")
    return out


def for_agent(diags: list[Diag], limit=6000) -> str:
    """Factual statements for a model's context. No instructions beyond what the finding itself implies."""
    parts = []
    weak = [d for d in diags if d.kind == "unverified"]
    for d in [d for d in diags if d.kind != "unverified"] + weak[:8]:
        parts.append(f"- {label(d)} {d.file}:{d.line} {d.message}{MAY[d.gate] if d.level else ''}")
        parts += [f"    {x}" for x in d.detail[:6]]
    if len(weak) > 8:
        parts.append(f"- unverified 항목이 {len(weak) - 8}건 더 있다 (.evc/last.json)")
    s = "\n".join(parts)
    return s if len(s) <= limit else s[:limit] + "\n... (잘림: .evc/last.json 에 전체 보고가 있다)"
