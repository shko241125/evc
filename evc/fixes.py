"""`evc fix`: an edit a compiler proposes, tried before it is offered.

rustc marks some of its suggestions as safe to apply by machine, and gcc prints fix-it hints. evc
carries those with the finding (`fix`), and here applies them to a copy of the change and asks the
same compiler again. A proposal is "confirmed" when the finding it belongs to is gone and nothing
new appeared. That is all it means: the compiler now accepts the code. Whether the code does what
was meant is what the tests and the rest of `evc check` are for (rustc's answer to a use after
move is `.clone()`, which compiles and may still not be what was wanted).

Nothing in the working tree is touched unless `apply` is set, and then only confirmed proposals
are written, and only to files that still read as they did when they were checked.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from collections import Counter, defaultdict
from pathlib import Path

from . import behavior, outcomes, policy
from .gitio import changed_paths, head_sha
from .langs import Finding


def _apply(data: bytes, parts) -> bytes | None:
    """`data` with the parts [(start, end, replacement)] applied; None if they overlap or do not fit."""
    last = len(data) + 1
    for start, end, repl in sorted(parts, reverse=True):
        if not (0 <= start <= end <= len(data)) or end > last:
            return None
        data = data[:start] + repl.encode() + data[end:]
        last = start
    return data


def _keys(p, result) -> Counter:
    """How often each finding (as `evc check` names it: file and symbol) is in a compiler run."""
    out = Counter()
    for f in map(Finding.of, result["findings"]):
        if not f.unsure:
            out[(p.out(f.file), f"{f.code}:{hashlib.sha1(f.key[2].encode()).hexdigest()[:8]}")] += 1
    return out


def _try(root, sha, changes, projs, edits, before, budget, originals):
    """Apply `edits` ({repo path: [(start, end, replacement)]}) to a copy of the change and run each
    project's compiler leg there. (findings now by project, problem or None)."""
    copy = behavior.snapshot_head(root, sha, changes, set(), name="fix_check")
    try:
        for path, parts in edits.items():
            try:
                data = (copy / path).read_bytes()
                # the offsets belong to the file as the compiler saw it
                new = _apply(data, parts) if data == originals.get(path) else None
            except OSError:
                new = None
            if new is None:
                return None, f"{path}: 제안이 파일과 맞지 않는다"
            (copy / path).write_bytes(new)
        after = {}
        for p in projs:
            mine = [rel for s, rel in p.changes(changes) if s != "D"]
            r = outcomes._check_once(p, copy, behavior.cache_dir(root, sha) / f"check_{p.slug}" / "head", mine, budget)
            if r is None or r["failed"] or r["truncated"]:
                return None, f"{p.ad.tool} 가 제안을 적용한 사본에서 결과를 내지 못했다"
            after[p.slug] = _keys(p, r)
        return after, None
    finally:
        shutil.rmtree(copy, ignore_errors=True)


def _bytes(root: Path, path: str):
    try:
        return (root / path).read_bytes()
    except OSError:
        return None


def run(root: Path, budget: float = 60.0, apply: bool = False, execution: str | None = None) -> dict:
    sha, changes = head_sha(root), changed_paths(root)
    stats, found, with_fix, before = {}, [], [], {}
    try:
        scope = policy.execution(policy.at_head(root), execution)
    except Exception:
        scope = policy.EXECUTION[-1]
    held = []
    # the changed files as they are now: every offset below is into these bytes
    seen_at_start = {path: _bytes(root, path) for s, path in changes if s != "D"}
    projs = outcomes.projects(root, changes)
    for p in projs:
        if scope != "run" and p.ad.runs_code(p.dir):
            held.append(p.label(p.ad.tool))               # the same scope as `evc check`: this compiler runs build code
            continue
        diags = outcomes.compiler_leg(p, sha, changes, budget, stats)
        fixable = [d for d in diags if d.fix]
        if fixable:
            with_fix.append(p)
            found += fixable
            head = json.loads((behavior.cache_dir(root, sha) / f"head_check_{p.slug}.json").read_text())
            before[p.slug] = _keys(p, head)
    report = dict(head=sha, proposals=[], applied=[], held=held, skipped=[])
    if not found:
        return report
    originals = {part["file"]: seen_at_start.get(part["file"]) for d in found for part in d.fix}
    moved = sorted(path for path, data in originals.items() if data is None or _bytes(root, path) != data)
    if moved:                                             # edited while the compiler was looking at it
        report["skipped"] = moved
        return report

    def edits_of(diags):
        out = defaultdict(list)
        for d in diags:
            for part in d.fix:
                out[part["file"]].append((part["start"], part["end"], part["replacement"]))
        return out

    def judge(diags):
        after, problem = _try(root, sha, changes, with_fix, edits_of(diags), before, budget, originals)
        if problem:
            return {d.id: problem for d in diags}
        verdict = {}
        appeared = [k for slug in after for k, n in after[slug].items() if n > before[slug].get(k, 0)]
        for d in diags:
            key = (d.file, d.symbol)
            gone = any(after[slug].get(key, 0) < before[slug].get(key, 0) for slug in after)
            if not gone:
                verdict[d.id] = "적용해도 이 발견이 남는다"
            elif appeared:
                verdict[d.id] = f"적용하면 새 발견이 생긴다: {appeared[0][0]}"
            else:
                verdict[d.id] = None
        return verdict

    verdict = judge(found)
    if any(verdict.values()) and len(found) > 1:      # together they do not hold: ask about each alone
        verdict = {}
        for d in found[:8]:
            verdict.update(judge([d]))
        for d in found[8:]:
            verdict[d.id] = "한 번에 여덟 개까지만 따로 확인한다"
    confirmed = [d for d in found if verdict.get(d.id) is None]
    if len(confirmed) > 1 and any(judge(confirmed).values()):
        confirmed = confirmed[:1]                     # each holds alone but not together: offer one at a time
        for d in found:
            if d not in confirmed and verdict.get(d.id) is None:
                verdict[d.id] = "다른 제안과 함께 적용하면 확인되지 않는다. 하나씩 적용한다"

    for d in found:
        texts = []
        for part in d.fix:
            try:
                old = (root / part["file"]).read_bytes()[part["start"]:part["end"]].decode(errors="replace")
            except OSError:
                old = ""
            texts.append(dict(file=part["file"], start=part["start"], end=part["end"], old=old,
                              new=part["replacement"]))
        report["proposals"].append(dict(id=d.id, file=d.file, line=d.line, message=d.message, tool_code=d.tool_code,
                                        confirmed=verdict.get(d.id) is None, why=verdict.get(d.id), edits=texts))
    if apply and confirmed:
        for path, parts in edits_of(confirmed).items():
            now = _bytes(root, path)
            if now is None or now != originals[path]:     # it no longer reads as it did when it was checked
                report["skipped"].append(path)
                continue
            new = _apply(now, parts)
            if new is not None:
                (root / path).write_bytes(new)
                report["applied"].append(path)
    return report


def render(report) -> str:
    out = []
    for pr in report["proposals"]:
        code = f" ({pr['tool_code']})" if pr["tool_code"] else ""
        out.append(f"{pr['file']}:{pr['line']}  {pr['message']}{code}")
        for e in pr["edits"]:
            old, new = e["old"], e["new"]
            what = f"`{new}` 를 넣는다" if not old else f"`{old}` 를 지운다" if not new else f"`{old}` → `{new}`"
            out.append(f"    {e['file']}: {what}")
        if pr["confirmed"]:
            out.append("    확인됨: 적용하면 컴파일러의 이 발견이 사라지고 새 발견이 없다. 동작이 의도와 같은지는 "
                       "확인하지 않았다")
        else:
            out.append(f"    확인되지 않음: {pr['why']}")
    for tool in report.get("held", []):
        out.append(f"evc fix: 실행 범위 때문에 {tool} 를 실행하지 않았다. 그 도구의 제안은 보지 못했다.")
    for path in report.get("skipped", []):
        out.append(f"evc fix: {path} 이 검사하는 동안 바뀌었다. 쓰지 않았다. 다시 실행한다.")
    if not report["proposals"]:
        out.append("evc fix: 컴파일러가 제안한 수정이 없다.")
    elif report["applied"]:
        out.append(f"evc fix: 확인된 제안을 적용했다: {', '.join(report['applied'])}. `evc check` 로 다시 확인한다.")
    else:
        n = sum(1 for pr in report["proposals"] if pr["confirmed"])
        out.append(f"evc fix: 제안 {len(report['proposals'])}건 중 {n}건 확인됨. 적용하려면 `evc fix --apply`.")
    return "\n".join(out)
