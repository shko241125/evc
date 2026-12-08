"""Turn a report into text for people, for editors and for agents."""
from __future__ import annotations

from .model import Diag

LABEL = {"syntax": "error[syntax]", "regress": "error[regress]", "crash": "error[crash]",
         "pinned": "confirm[pinned]", "integrity": "confirm[integrity]",
         "changed": "changed", "unverified": "unverified", "note": "note"}


def text(report, verbose=True) -> str:
    diags: list[Diag] = report["_diags"]
    st = report["stats"]
    lines = []
    for d in diags:
        lines.append(f"{LABEL[d.kind]} {d.file}:{d.line}  {d.message}  ({d.id})")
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
        parts.append(f"- {LABEL[d.kind]} {d.file}:{d.line} {d.message}")
        parts += [f"    {x}" for x in d.detail[:6]]
    if len(weak) > 8:
        parts.append(f"- unverified 항목이 {len(weak) - 8}건 더 있다 (.evc/last.json)")
    s = "\n".join(parts)
    return s if len(s) <= limit else s[:limit] + "\n... (잘림: .evc/last.json 에 전체 보고가 있다)"
