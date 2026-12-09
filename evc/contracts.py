"""Contracts: a few inputs and what the program must answer, kept next to a single-file program.

    range.c
    range.c.contract.json    {"profile": "c", "anchor": "n <", "description": "0 이상 10 미만",
                              "cases": [{"input": "9", "expected": true}, {"input": "10", "expected": false}]}

The file format is that of InlineContracts (github.com/shko241125/InlineContracts), so the same
sidecar works in both tools. What differs is which contract counts. Here it is the one at HEAD,
run against the code as it was at HEAD and as it is now:

    held before, does not hold now   a regression: blocks, like a failing pre-change test
    did not hold before either       not this change's doing: said, not blocked
    the change also edited that case a question for a person (the same rule as for edited tests)
    could not be run before          no evidence either way: said

A contract the change adds is not evidence for this change; it is from the next commit on. A
change cannot make itself look good by editing its own expectations.

A program gets its input as its one argument and prints `true` or `false` (or, for a string
`expected`, exactly that text). It runs in an empty temporary directory with a bare environment,
a time limit and an output limit. That is tidiness, not a sandbox: the program runs with the
user's rights, as the project's tests already do.
"""
from __future__ import annotations

import hashlib
import json
import os
import resource
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import behavior
from .gitio import git, head_hunks, show_head
from .model import Diag

SUFFIX = ".contract.json"
MAX_CASES = 20
BUILD_SECONDS, CASE_SECONDS, SIDE_SECONDS = 20.0, 2.0, 15.0
MAX_OUTPUT = 64 * 1024
MAX_SOURCE = 256 * 1024

BY_SUFFIX = {".c": "c", ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp", ".java": "java", ".py": "python",
             ".js": "node", ".cjs": "node", ".mjs": "node", ".rs": "rust", ".go": "go", ".awk": "awk"}
# profile: (program that must exist, build command or None, run command). {file} {bin} {dir} {stem} {input}
PROFILES = {
    "python": ("python3", None, ["python3", "-I", "{file}", "{input}"]),
    "node":   ("node", None, ["node", "{file}", "{input}"]),
    "awk":    ("awk", None, ["awk", "-v", "n={input}", "-f", "{file}"]),
    "c":      ("gcc", ["gcc", "{file}", "-o", "{bin}"], ["{bin}", "{input}"]),
    "cpp":    ("g++", ["g++", "{file}", "-o", "{bin}"], ["{bin}", "{input}"]),
    "rust":   ("rustc", ["rustc", "--edition=2021", "-o", "{bin}", "{file}"], ["{bin}", "{input}"]),
    "go":     ("go", ["go", "build", "-o", "{bin}", "{file}"], ["{bin}", "{input}"]),
    "java":   ("javac", ["javac", "-proc:none", "-encoding", "UTF-8", "-d", "{dir}", "{file}"],
               ["java", "-cp", "{dir}", "{stem}", "{input}"]),
}
_PASS_ENV = ("RUSTUP_HOME", "CARGO_HOME", "RUSTUP_TOOLCHAIN", "GOROOT", "GOPATH", "GOCACHE", "GOMODCACHE", "JAVA_HOME")
_tool_env: dict = {}


class Bad(ValueError):
    """A contract file that cannot be used."""


def parse(text: str) -> dict:
    """A validated contract. Raises Bad with what is wrong with it."""
    try:
        raw = json.loads(text)
    except ValueError as e:
        raise Bad(f"JSON이 아니다: {e}") from None
    if not isinstance(raw, dict):
        raise Bad("객체가 아니다")
    cases = raw.get("cases")
    if not isinstance(cases, list) or not 1 <= len(cases) <= MAX_CASES:
        raise Bad(f"cases에 사례가 1~{MAX_CASES}개 있어야 한다")
    seen, out = set(), []
    for c in cases:
        if not isinstance(c, dict) or not isinstance(c.get("input"), str) or len(c["input"]) > 256 or "\0" in c["input"]:
            raise Bad("사례마다 256자 이하의 문자열 input이 있어야 한다")
        if not isinstance(c.get("expected"), (bool, str)) or (isinstance(c["expected"], str) and len(c["expected"]) > 4096):
            raise Bad("사례마다 expected가 true/false 또는 문자열이어야 한다")
        if c["input"] in seen:
            raise Bad(f"input이 겹친다: {c['input']!r}")
        seen.add(c["input"])
        out.append(dict(input=c["input"], expected=c["expected"]))
    profile = raw.get("profile")
    if profile is not None and not isinstance(profile, str):
        raise Bad("profile이 문자열이 아니다")
    anchor = raw.get("anchor") if isinstance(raw.get("anchor"), str) and "\n" not in raw.get("anchor", "") else ""
    desc = raw.get("description") if isinstance(raw.get("description"), str) else ""
    return dict(profile=profile, anchor=anchor, description=desc[:1000], cases=out)


def profile_for(path: str, spec: dict):
    name = spec.get("profile") or BY_SUFFIX.get(Path(path).suffix)
    return name if name in PROFILES else None


def anchor_line(text: str, anchor: str) -> int:
    """The one line that holds the anchor, 1-based; 0 if there is none or more than one."""
    if not anchor:
        return 0
    hits = [i for i, line in enumerate(text.splitlines(), 1) if anchor in line]
    return hits[0] if len(hits) == 1 else 0


# --- running --------------------------------------------------------------------------------------
def _env(home: Path) -> dict:
    if not _tool_env:
        # Toolchains that keep their own state under the real home directory still need to find it.
        _tool_env["PATH"] = os.environ.get("PATH", "")
        for k in _PASS_ENV:
            if os.environ.get(k):
                _tool_env[k] = os.environ[k]
        real = Path.home()
        for k, d in (("RUSTUP_HOME", real / ".rustup"), ("CARGO_HOME", real / ".cargo")):
            if k not in _tool_env and d.is_dir():
                _tool_env[k] = str(d)
        if "GOCACHE" not in _tool_env and shutil.which("go"):
            try:
                _tool_env["GOCACHE"] = subprocess.run(["go", "env", "GOCACHE"], capture_output=True, text=True,
                                                      timeout=10).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                pass
    return {**_tool_env, "LANG": "C", "HOME": str(home), "TMPDIR": str(home), "GO111MODULE": "off",
            "JAVA_TOOL_OPTIONS": ""}


def _limits():
    resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024 * 1024, 64 * 1024 * 1024))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def _run(cmd, cwd: Path, home: Path, seconds: float):
    """(exit code or None if killed, stdout, why it has no answer or '')."""
    out_path, err_path = home / ".evc-out", home / ".evc-err"
    try:
        with open(out_path, "wb") as so, open(err_path, "wb") as se:
            p = subprocess.Popen(cmd, cwd=cwd, env=_env(home), stdin=subprocess.DEVNULL, stdout=so, stderr=se,
                                 start_new_session=True, preexec_fn=_limits)
            try:
                rc = p.wait(timeout=seconds)
                why = ""
            except subprocess.TimeoutExpired:
                rc, why = None, f"{seconds:g}초 안에 끝나지 않았다"
            behavior._sweep(p.pid)
            p.wait()
    except OSError as e:
        return None, "", f"실행하지 못했다: {e.strerror or e}"
    if out_path.stat().st_size > MAX_OUTPUT:
        return rc, "", "출력이 64KiB를 넘는다"
    out = out_path.read_bytes()
    if rc is not None and rc != 0:
        err = " ".join(err_path.read_bytes()[-300:].decode(errors="replace").split())
        why = f"종료 코드 {rc}" + (f": {err[-160:]}" if err else "")
    return rc, out.decode(errors="replace"), why


def _answer(out: str, expected):
    """(the value the program gave, comparable with `expected`; why there is none)."""
    token = out.strip()
    if isinstance(expected, bool):
        if token not in ("true", "false"):
            return None, f"true/false가 아닌 출력: {token[:40]!r}"
        return token == "true", ""
    return token, ""


def observe(text: str, filename: str, profile: str, cases, only=None) -> dict:
    """Run the cases against one version of the program. {input: (value or None, why)}; and
    {"<build>": why} alone if it could not be built."""
    tool, build, run = PROFILES[profile]
    if shutil.which(tool) is None:
        return {"<build>": f"{tool} 가 없다"}
    if len(text.encode()) > MAX_SOURCE:
        return {"<build>": "파일이 256KiB를 넘는다"}
    work = Path(tempfile.mkdtemp(prefix="evc-contract-"))
    try:
        src = work / "src"
        src.mkdir()
        file = src / Path(filename).name
        file.write_text(text)
        fill = {"{file}": str(file), "{bin}": str(src / "program.bin"), "{dir}": str(src), "{stem}": file.stem}

        def words(cmd, given=None):
            # each word is passed as it is: no shell ever sees the input
            return [fill[w] if w in fill else w.replace("{input}", given) if given is not None else w for w in cmd]

        if build:
            rc, _, why = _run(words(build), src, work, BUILD_SECONDS)
            if rc != 0:
                return {"<build>": "빌드하지 못했다" + (f" ({why})" if why else "")}
        res, until = {}, time.time() + SIDE_SECONDS
        for i, c in enumerate(cases):
            if only is not None and c["input"] not in only:
                continue
            left = until - time.time()
            if left < 0.2:
                res[c["input"]] = (None, "사례 묶음의 시간 한도를 넘었다")
                continue
            cwd = work / f"case-{i}"
            cwd.mkdir()
            rc, out, why = _run(words(run, c["input"]), cwd, work, min(CASE_SECONDS, left))
            res[c["input"]] = (None, why) if why else _answer(out, c["expected"])
        return res
    finally:
        shutil.rmtree(work, ignore_errors=True)


def compare(cases, before: dict, after: dict):
    """Each case as regression | existing | fixed | unchanged | unverified, and the counts.

    "Now" without an answer (a crash, a timeout, output that is no answer) is not holding. "Before"
    without an answer is no evidence: what the change did to that case cannot be said."""
    counts = dict(regression=0, existing=0, fixed=0, unchanged=0, unverified=0)
    rows = []
    for c in cases:
        prev, pwhy = before.get(c["input"], (None, before.get("<build>", "실행하지 않았다")))
        now, nwhy = after.get(c["input"], (None, after.get("<build>", "실행하지 않았다")))
        held, holds = prev is not None and prev == c["expected"], now is not None and now == c["expected"]
        if prev is None or c["input"] not in after and "<build>" not in after:
            status = "unverified"
        elif holds:
            status = "unchanged" if held else "fixed"
        else:
            status = "regression" if held else "existing"
        counts[status] += 1
        rows.append(dict(input=c["input"], expected=c["expected"], previous=prev, actual=now, status=status,
                         why=(pwhy if prev is None else nwhy) or ""))
    return rows, counts


def _show(v) -> str:
    return "없음" if v is None else json.dumps(v, ensure_ascii=False)


# --- what a change did to the contracts themselves (no running) ------------------------------------
def _pairs(root: Path, changes):
    """(source path, contract path, source status, contract status or None) for every contract this
    change is about: its source changed, or the contract itself did."""
    status = dict((p, s) for s, p in changes)
    known = set(git(root, "ls-files", "--", "*" + SUFFIX, check=False).splitlines())      # one call, however large the change
    seen, out = set(), []
    for s, path in changes:
        src = path[:-len(SUFFIX)] if path.endswith(SUFFIX) else path
        if src in seen:
            continue
        seen.add(src)
        cpath = src + SUFFIX
        if cpath in status or cpath in known:
            out.append((src, cpath, status.get(src), status.get(cpath)))
    return out


def _load(root: Path, cpath: str, cstatus):
    """(the contract at HEAD or None, the contract now or None, problems)."""
    head_text = show_head(root, cpath) if cstatus != "A" else None
    now_text = None
    if cstatus != "D":
        try:
            now_text = (root / cpath).read_text(errors="replace")
        except OSError:
            now_text = None
    problems, head, now = [], None, None
    for text, where in ((head_text, "HEAD"), (now_text, "작업 트리")):
        if text is None:
            continue
        try:
            spec = parse(text)
        except Bad as e:
            problems.append(f"{where}의 계약을 읽지 못했다: {e}")
            continue
        if where == "HEAD":
            head = spec
        else:
            now = spec
    return head, now, problems


def fast(root: Path, changes) -> list[Diag]:
    """A contract that lost cases or changed what it expects, or was deleted: like a weakened test."""
    diags = []
    for src, cpath, sstatus, cstatus in _pairs(root, changes):
        if cstatus is None:
            continue
        head, now, problems = _load(root, cpath, cstatus)
        for msg in problems:
            diags.append(Diag("note", cpath, 1, msg, symbol="<contract-unreadable>"))
        if head is None:
            continue
        if cstatus == "D":
            if sstatus != "D":
                diags.append(Diag("integrity", cpath, 1, f"계약 파일이 삭제됐다 (사례 {len(head['cases'])}개)",
                                  symbol="<contract-deleted>", at_line=False, files=[src]))
            continue
        if now is None:
            continue
        want = {c["input"]: c["expected"] for c in now["cases"]}
        gone = [c["input"] for c in head["cases"] if c["input"] not in want]
        flipped = [c["input"] for c in head["cases"] if c["input"] in want and want[c["input"]] != c["expected"]]
        if gone:
            diags.append(Diag("integrity", cpath, 1, f"계약에서 사례 {len(gone)}개가 사라졌다: "
                              + ", ".join(map(_show, gone[:3])), symbol="<contract-removed>", detail=gone[:8],
                              at_line=False, files=[src]))
        if flipped:
            diags.append(Diag("integrity", cpath, 1, f"계약의 기대값 {len(flipped)}개가 바뀌었다: 입력 "
                              + ", ".join(map(_show, flipped[:3])), symbol="<contract-expected>", detail=flipped[:8],
                              at_line=False, files=[src]))
    return diags


# --- the leg --------------------------------------------------------------------------------------
def check(root: Path, sha: str, changes, stats: dict, hold: str = "", broken=()) -> list[Diag]:
    """Run HEAD's contracts on the code before and after the change. `hold`: why nothing may be run.
    `broken`: files a syntax or compile finding was already reported for."""
    diags = []
    total = dict(regression=0, existing=0, fixed=0, unchanged=0, unverified=0)
    for src, cpath, sstatus, cstatus in _pairs(root, changes):
        head, now, _ = _load(root, cpath, cstatus)
        if head is None or sstatus is None:
            continue                      # a new contract, or one whose program did not change
        n = len(head["cases"])
        base_text = show_head(root, src) if sstatus != "A" else None
        try:
            head_text = (root / src).read_text(errors="replace") if sstatus != "D" else None
        except OSError:
            head_text = None
        if base_text is None or head_text is None:
            if sstatus == "D" and cstatus != "D":
                diags.append(Diag("note", cpath, 1, f"계약이 가리키는 파일 {src} 이 삭제됐다. 사례 {n}개에는 결과가 없다",
                                  symbol="<contract-orphan>"))
            continue
        # Where to show it: the contract's anchor if the changed code still has that one line; else
        # the first line the change touched (the anchor itself may be what was edited).
        line = anchor_line(head_text, head["anchor"])
        hunks = head_hunks(root, src) if sstatus == "M" else []
        where = dict(line=line or (hunks[0][0] if hunks else 1), at_line=bool(line))
        profile = profile_for(src, head)
        if profile is None or hold:
            why = hold or f"실행 프로필이 없다 ({head.get('profile') or Path(src).suffix or src})"
            total["unverified"] += n
            diags.append(Diag("unverified", src, where["line"], f"계약 사례 {n}개를 실행하지 않았다: {why}",
                              symbol="<contract>", at_line=False, files=[cpath]))
            continue

        key = hashlib.sha1(json.dumps([src, profile, head["cases"], base_text], sort_keys=True).encode()).hexdigest()[:12]
        cfile = behavior.cache_dir(root, sha) / f"contract_{key}.json"
        if cfile.exists():
            before = {k: tuple(v) if isinstance(v, list) else v for k, v in json.loads(cfile.read_text()).items()}
        else:
            before = observe(base_text, src, profile, head["cases"])
            cfile.write_text(json.dumps(before))
        after = observe(head_text, src, profile, head["cases"])
        if "<build>" in after and src in broken:
            # the reason is already a finding of its own; these cases are its consequence
            total["unverified"] += n
            diags.append(Diag("note", src, where["line"], f"변경 뒤 코드를 빌드하지 못해 계약 사례 {n}개를 실행하지 못했다",
                              symbol="<contract-unbuilt>"))
            continue
        rows, counts = compare(head["cases"], before, after)

        # A regression counts only if it shows again: once more on both sides, those cases alone.
        suspects = {r["input"] for r in rows if r["status"] == "regression"}
        unsteady = set()
        if suspects:
            again_b = observe(base_text, src, profile, head["cases"], only=suspects)
            again_a = observe(head_text, src, profile, head["cases"], only=suspects)
            rows2, _ = compare([c for c in head["cases"] if c["input"] in suspects], again_b, again_a)
            unsteady = {r["input"] for r in rows2 if r["status"] != "regression"}
            for r in rows:
                if r["input"] in unsteady:
                    counts["regression"] -= 1
                    counts["unverified"] += 1
                    r["status"], r["why"] = "unverified", "다시 실행하니 결과가 달랐다"
        for k in total:
            total[k] += counts[k]

        def say(r):
            got = _show(r["actual"]) if r["actual"] is not None else (r["why"] or "답이 없다")
            return f"입력 {_show(r['input'])}: 기대 {_show(r['expected'])}, 변경 전 {_show(r['previous'])}, 변경 뒤 {got}"

        want_now = {c["input"]: c["expected"] for c in now["cases"]} if now else {}
        edited = {r["input"] for r in rows if cstatus is not None and want_now.get(r["input"], r["expected"]) != r["expected"]}
        if cstatus == "D" or (cstatus is not None and now is None):
            edited = {r["input"] for r in rows}
        elif cstatus is not None:
            edited |= {r["input"] for r in rows if r["input"] not in want_now}
        regress = [r for r in rows if r["status"] == "regression"]
        desc = [f"계약: {head['description']}"] if head["description"] else []
        for kind, group in (("regress", [r for r in regress if r["input"] not in edited]),
                            ("pinned", [r for r in regress if r["input"] in edited])):
            if not group:
                continue
            first = group[0]
            got = _show(first["actual"]) if first["actual"] is not None else (first["why"] or "답이 없다")
            msg = (f"계약 사례 {len(group)}개가 변경 전에는 맞았고 지금은 어긋난다: 입력 {_show(first['input'])} · "
                   f"기대 {_show(first['expected'])} · 실제 {got}")
            if kind == "pinned":
                msg += ". 이 변경은 그 사례의 기대값도 고쳤다. 의도한 동작 변경인지는 사람이 확인해야 한다"
            diags.append(Diag(kind, src, where["line"], msg, symbol=f"<contract-{kind}>", at_line=where["at_line"],
                              detail=desc + [say(r) for r in group[:8]] + ["기준은 HEAD의 계약이다. 변경 전 코드와 변경 뒤 코드에 "
                                                                            "같은 입력을 넣어 두 번씩 확인했다"],
                              related=[dict(file=cpath, line=1, message="HEAD의 계약")], files=[cpath]))
        old = [r for r in rows if r["status"] == "existing"]
        if old:
            diags.append(Diag("note", src, where["line"], f"계약 사례 {len(old)}개는 변경 전에도 어긋났다. 이 변경이 만든 "
                              "것이 아니어서 차단하지 않는다", symbol="<contract-existing>", detail=[say(r) for r in old[:5]]))
        unk = [r for r in rows if r["status"] == "unverified"]
        if unk:
            diags.append(Diag("unverified", src, where["line"], f"계약 사례 {len(unk)}개에는 증거가 없다: "
                              f"{unk[0]['why'] or '변경 전 코드에서 답을 얻지 못했다'}", symbol="<contract>", at_line=False,
                              detail=[say(r) for r in unk[:5]], files=[cpath]))
    if any(total.values()):
        stats["contracts"] = total
    return diags
