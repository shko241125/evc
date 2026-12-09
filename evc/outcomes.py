"""What every language gets (levels 1 and 2 of evc/langs.py).

Two questions, each asked of HEAD and of the change, so that only the difference is reported:

  the compiler leg   does the project's own compiler or type checker accept the code?
                     A message it already gave at HEAD is not the change's doing and is left out.
  the test leg       do the tests as they were at HEAD still pass on the changed code?
                     Same rule as for Python: the tests the change brings along are not evidence,
                     a failure counts only if it reproduces, and a failing test the change also
                     touched is a question for a human, not a block.

Both sides of each question run in copies under .evc/cache/<HEAD>/, never in the working tree: the
two copies then hold the same set of files (what git tracks, plus generated code borrowed from the
working tree), and whatever else lies around in the working tree cannot tip the comparison.

A repository may hold several projects (a Go module in backend/, a package.json in web/). Each
changed file belongs to the nearest project directory above it, and each project is checked on
its own, in its own directory of the copies.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from . import behavior
from .gitio import head_hunks, show_head
from .langs import ADAPTERS, CHECK_ONLY, Adapter
from .model import Diag

MAX_COMPILE_DIAGS = 30
DOC_SUFFIXES = (".md", ".rst", ".adoc")                  # prose: no reason to run anything
SKIP_TOP = {".github", ".vscode", ".claude", ".idea", ".evc"}


class Proj:
    """One adapter applied to one project directory of the repository."""

    def __init__(self, ad: Adapter, root: Path, sub: str):
        self.ad, self.root, self.sub = ad, root, sub
        self.dir = root / sub if sub else root
        self.slug = re.sub(r"\W", "_", f"{ad.name}_{sub or 'root'}")     # also a valid package name (mypy)

    def label(self, word: str) -> str:
        return word if not self.sub else f"{word} ({self.sub})"

    def inside(self, path: str):
        """A repository path as a path inside this project, or None."""
        if not self.sub:
            return path
        return path[len(self.sub) + 1:] if path.startswith(self.sub + "/") else None

    def out(self, rel: str) -> str:
        return f"{self.sub}/{rel}" if self.sub else rel

    def at(self, snap: Path) -> Path:
        return snap / self.sub if self.sub else snap

    def changes(self, changes):
        return [(s, rel) for s, p in changes if (rel := self.inside(p)) is not None]


def projects(root: Path, changes) -> list[Proj]:
    """The projects this change may affect: for each changed file that is not prose, the nearest
    directory above it that holds a project file of an installed toolchain."""
    found = {}
    for ad in ADAPTERS:
        if not ad.available():
            continue
        for _, path in changes:
            parts = Path(path).parts
            if not parts or parts[0] in SKIP_TOP or path.endswith(DOC_SUFFIXES):
                continue
            if ad.marker is None:         # a language checked file by file: the repository is the project
                if ad.owns(path):
                    found.setdefault((ad.name, ""), Proj(ad, root, ""))
                continue
            d = Path(path).parent
            while True:
                if (root / d / ad.marker).is_file():
                    sub = "" if str(d) in (".", "") else d.as_posix()
                    found.setdefault((ad.name, sub), Proj(ad, root, sub))
                    break
                if str(d) in (".", ""):
                    break
                d = d.parent
    return list(found.values())


def _link_deps(p: Proj, snap: Path):
    """Dependencies are not in git. Link the project's own and, for a workspace, those above it."""
    here = Path(p.sub) if p.sub else Path(".")
    for anc in [here, *here.parents]:
        for d in p.ad.dep_dirs:
            src, dst = p.root / anc / d, snap / anc / d
            if src.is_dir() and not dst.exists() and dst.parent.is_dir():
                os.symlink(src, dst)


def _changed_lines(p: Proj, rel: str, status: str) -> set:
    if status == "A":
        return set(range(1, len((_read(p.dir, rel) or "").splitlines()) + 1))
    return {n for start, count in head_hunks(p.root, p.out(rel)) for n in range(start, start + count)}


def _read(root: Path, path: str):
    try:
        return (root / path).read_text(errors="replace")
    except OSError:
        return None


def _test_side(ad: Adapter, status: str, rel: str) -> bool:
    """Is this changed file kept out of the changed copy the pre-change tests run in?

    Test files and what only tests use are. A new code file is not, unless the test runner would
    take it for a test: a new helper cannot change what the old tests do, and the changed code may
    need it (src/testing/clock.js imported by src/cart.js)."""
    if not ad.is_test(rel):
        return False
    return not (status == "A" and rel.endswith(ad.suffixes) and not ad.test_named(rel))


# --- without running anything ---------------------------------------------------------------------
def _new_syntax_errors(p: Proj, mine) -> list:
    status = {rel: s for s, rel in mine}
    try:
        found = p.ad.syntax(p.dir, [rel for s, rel in mine if s != "D" and p.ad.owns(rel)])
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for f in found:
        base = show_head(p.root, p.out(f.file)) if status.get(f.file) == "M" else None
        if base is not None:              # did it parse before? A fixture that never did is not a finding.
            with tempfile.TemporaryDirectory() as tmp:
                name = Path(f.file).name
                (Path(tmp) / name).write_text(base)
                if p.ad.marker and (p.dir / p.ad.marker).is_file():
                    shutil.copy(p.dir / p.ad.marker, Path(tmp) / p.ad.marker)
                try:
                    if p.ad.syntax(Path(tmp), [name]):
                        continue
                except (OSError, subprocess.SubprocessError):
                    pass
        out.append(f)
    return out


def fast(root: Path, changes, projs=None) -> list[Diag]:
    """Syntax errors and weakened tests: what can be said in well under a second."""
    diags = []
    for p in (projects(root, changes) if projs is None else projs):
        ad, mine = p.ad, [(s, rel) for s, rel in p.changes(changes)]
        for f in _new_syntax_errors(p, mine):
            diags.append(Diag("syntax", p.out(f.file), f.line, f"구문 오류: {f.message}", symbol="<file>"))
        tests = [(s, rel) for s, rel in mine if ad.is_test(rel) and rel.endswith(ad.suffixes)]
        added = set()
        for s, rel in tests:
            if s == "A":
                added |= ad.tests_and_asserts(_read(p.dir, rel) or "")[0]
        for s, rel in tests:
            base = show_head(root, p.out(rel)) if s != "A" else None
            if base is None:
                continue
            bn, ba, bs = ad.tests_and_asserts(base)
            if s == "D":
                lost = sorted(bn - added)
                if lost:
                    diags.append(Diag("integrity", p.out(rel), 1, f"테스트 파일이 삭제됐다 (테스트 {len(lost)}개)",
                                      symbol="<file>", detail=lost[:8], at_line=False))
                continue
            hn, ha, hs = ad.tests_and_asserts(_read(p.dir, rel) or "")
            gone = sorted(bn - hn - added)
            if gone:
                diags.append(Diag("integrity", p.out(rel), 1, f"테스트 {len(gone)}개가 사라졌다: {', '.join(gone[:3])}",
                                  symbol="<removed>", detail=gone[:8], at_line=False))
            if ha < ba:
                diags.append(Diag("integrity", p.out(rel), 1, f"이 테스트 파일의 검증이 줄었다 (assertion {ba}개 → {ha}개)",
                                  symbol="<asserts>", at_line=False))
            if hs > bs:
                diags.append(Diag("integrity", p.out(rel), 1, f"이 테스트 파일에 skip이 늘었다 ({bs}개 → {hs}개)",
                                  symbol="<skip>", at_line=False))
    return diags


# --- the compiler leg -----------------------------------------------------------------------------
def _check_once(p: Proj, snap: Path, cache: Path, files, budget: float):
    """Run the checker in one copy. None if there is nothing to run there."""
    _link_deps(p, snap)
    cmd = p.ad.check_cmd(p.dir, p.at(snap), cache, files)
    if cmd is None:
        return None
    cache.mkdir(parents=True, exist_ok=True)
    p.ad.prepare(p.at(snap))
    cmds = cmd if isinstance(cmd[0], list) else [cmd]
    out, rc, truncated, seconds, left = "", 0, False, 0.0, budget
    for one in cmds:                      # a language checked file by file asks one question per file
        r = behavior.run_cmd(one, p.at(snap), max(2.0, left))
        out += r["out"] + "\n"
        seconds += r["s"]
        left -= r["s"]
        rc = rc or (r["rc"] or 0)
        if r["truncated"]:
            truncated = True
            break
    # the copy's own path and name must not tell the two sides apart, nor show up in a message
    out = out.replace(str(p.at(snap)) + os.sep, "").replace(str(snap) + os.sep, "").replace(snap.name, "<copy>")
    found = p.ad.parse_check(out, p.at(snap))
    # Exit status without a single message we can read: the tool did not do its job (a bad flag, a
    # crash). That is not "no findings".
    failed = rc != 0 and not found and not truncated
    return dict(findings=[f.record() for f in found], truncated=truncated,
                failed=failed, tail=" ".join(out.split())[-200:], s=round(seconds, 2))


def compiler_leg(p: Proj, sha: str, changes, budget: float, stats: dict) -> list[Diag]:
    from .langs import Finding
    ad, root = p.ad, p.root
    cdir = behavior.cache_dir(root, sha)
    work = cdir / f"check_{p.slug}"
    mine = p.changes(changes)
    status = {rel: s for s, rel in mine}
    anchor = p.out(next((rel for s, rel in mine if ad.owns(rel) and s != "D"), mine[0][1]))
    base_snap = behavior.snapshot_base(root, sha)

    asked = ad.check_cmd(p.dir, p.at(base_snap), work / "base", [rel for _, rel in mine])    # what HEAD would be asked
    if asked is None:
        base = dict(findings=[], truncated=False, failed=False, tail="", s=0)
    else:
        shape = [str(c).replace(str(base_snap), "") for c in asked] + [ad.env_key(p.dir)]
        cfile = cdir / f"check_{p.slug}_{hashlib.sha1(json.dumps(shape).encode()).hexdigest()[:10]}.json"
        if cfile.exists():
            base = json.loads(cfile.read_text())
        else:
            copy = behavior._fresh_copy(base_snap, cdir / f"base_check_{p.slug}")
            base = _check_once(p, copy, work / "base", [rel for _, rel in mine], budget)
            shutil.rmtree(copy, ignore_errors=True)
            if not base["truncated"] and not base["failed"]:
                cfile.write_text(json.dumps(base))

    copy = behavior.snapshot_head(root, sha, changes, set(), name=f"head_check_{p.slug}")
    # deleted files are named too: the files that still use them are what needs compiling
    head = _check_once(p, copy, work / "head", [rel for _, rel in mine], budget)
    shutil.rmtree(copy, ignore_errors=True)
    if head is None:
        return []
    info = dict(base=len(base["findings"]), head=len(head["findings"]), new=0, seconds=head["s"])
    stats.setdefault("compilers", {})[p.label(ad.tool)] = info
    if base["truncated"] or head["truncated"]:
        return [Diag("note", anchor, 1, f"{ad.tool} 가 예산 {budget:.0f}초 안에 끝나지 않았다. 컴파일 검사를 건너뛴다",
                     symbol=f"<budget-{p.slug}>")]
    if base["failed"]:
        return [Diag("note", anchor, 1, f"{ad.tool} 가 기준 버전에서 결과를 내지 못했다. 컴파일 검사를 건너뛴다: "
                     f"{base['tail']}", symbol=f"<tool-{p.slug}>")]
    if head["failed"]:
        # It worked on HEAD and does not on the change: that is the change's doing, and the code
        # went unchecked. Not a block (nothing was read), not a passing remark either.
        return [Diag("unverified", anchor, 1, f"{ad.tool} 가 변경 전에는 결과를 냈고 변경 뒤에는 내지 못했다. 이 변경의 "
                     f"컴파일 검사 결과가 없다: {head['tail']}", symbol=f"<tool-{p.slug}>", at_line=False)]

    (cdir / f"head_check_{p.slug}.json").write_text(json.dumps(head))      # what `evc fix` compares against
    # A file the tool could not read to the end (a header or library it did not find) has no
    # result. Its messages are neither old nor new errors.
    unread = sorted({f.file for f in map(Finding.of, head["findings"]) if f.unsure})
    unread_before = {f.file for f in map(Finding.of, base["findings"]) if f.unsure}
    before = Counter(f.key for f in map(Finding.of, base["findings"]) if not f.unsure)
    by_key = defaultdict(list)
    for f in map(Finding.of, head["findings"]):
        if not f.unsure:
            by_key[f.key].append(f)
    new = []
    for key, items in by_key.items():
        # Checked without the project's build, an error the file already gave at HEAD is the
        # missing context speaking (a macro from the Makefile, a class from another module): the
        # same words once more are not a new error.
        extra = (0 if before.get(key) else len(items)) if ad.partial_context else len(items) - before.get(key, 0)
        if extra > 0:
            changed = _changed_lines(p, key[0], status[key[0]]) if key[0] in status else set()
            items.sort(key=lambda f: (f.line not in changed, f.line))     # prefer the ones on changed lines
            new += items[:extra]
    # A renamed file takes its old findings along: one that left a deleted file and one that
    # appeared in a new file with the same code and words are the same finding.
    left = Counter()
    for key, n in before.items():
        if status.get(key[0]) == "D":
            left[key[1:]] += n
    kept = []
    for f in sorted(new, key=lambda f: (f.file, f.line)):
        if status.get(f.file) == "A" and left[f.key[1:]] > 0:
            left[f.key[1:]] -= 1
            continue
        kept.append(f)
    kept.sort(key=lambda f: (f.level != "error", f.file, f.line))            # errors before warnings
    info["new"] = len(kept)
    if unread:
        info["unread"] = len(unread)
    diags = []
    for f in kept[:MAX_COMPILE_DIAGS]:
        # What the tool itself does not reject the code for (a warning) informs; so does a checker
        # the project never asked for.
        kind = "compile" if ad.blocking_check and f.level == "error" else "suspect"
        detail = [f"검사 도구: {ad.tool}" + (f" ({f.code})" if f.code not in ("go", "mypy", "error") else "")]
        detail += list(f.notes[:4])
        if f.file not in status:
            detail.append("이 파일은 고치지 않았다. 다른 파일의 변경이 이 오류를 만들었다")
        if before:
            detail.append(f"변경 전부터 있던 {ad.tool} 오류 {sum(before.values())}건은 빼고 보고한다")
        if not ad.blocking_check:
            detail.append(f"프로젝트가 {ad.tool} 를 설정하지 않았다. 그래서 차단하지 않는다")
        elif f.level != "error":
            detail.append(f"{ad.tool} 의 경고다. 도구가 코드를 거부한 것은 아니어서 차단하지 않는다")
        fix = [dict(file=p.out(x[0]), start=x[1], end=x[2], replacement=x[3]) for x in f.fixes]
        if fix:
            detail.append("도구가 고칠 곳을 제안했다. 확인하고 적용하려면 `evc fix`")
        diags.append(Diag(kind, p.out(f.file), f.line, f.message, detail=detail,
                          symbol=f"{f.code}:{hashlib.sha1(f.key[2].encode()).hexdigest()[:8]}",
                          tool_code=f.code if f.code not in ("go", "mypy", "error", "warning") else "",
                          col=f.col, end_col=f.end_col, fix=fix))
    for rel in unread[:5]:
        missing = [m.message for m in map(Finding.of, head["findings"]) if m.file == rel and m.unsure][:3]
        if rel in unread_before or status.get(rel) == "A":
            diags.append(Diag("note", p.out(rel), 1, f"{ad.tool} 가 이 파일을 끝까지 읽지 못했다 (찾지 못한 헤더나 "
                              "라이브러리가 있다). 이 파일에는 온전한 컴파일 검사 결과가 없다", symbol=f"<unread-{p.slug}>",
                              detail=missing))
        else:
            # readable at HEAD, not after the change: what the change added cannot be found here,
            # and whatever else it did to this file went unchecked
            diags.append(Diag("unverified", p.out(rel), 1, f"{ad.tool} 가 변경 전에는 이 파일을 끝까지 읽었고 변경 뒤에는 "
                              "읽지 못한다 (이 변경이 더한 헤더나 라이브러리를 찾지 못한다). 이 파일에는 온전한 컴파일 검사 "
                              "결과가 없다", symbol=f"<unread-{p.slug}>", detail=missing, at_line=False))
    if len(kept) > MAX_COMPILE_DIAGS:
        diags.append(Diag("note", anchor, 1, f"{ad.tool} 의 새 오류가 {len(kept) - MAX_COMPILE_DIAGS}건 더 있다",
                          symbol=f"<more-{p.slug}>"))
    return diags


# --- the test leg ---------------------------------------------------------------------------------
def _run_tests(p: Proj, snap: Path, tag: str, budget: float, select=None, cover=None):
    _link_deps(p, snap)
    outfile = snap.parent / f"{p.slug}.{tag}.out"
    outfile.unlink(missing_ok=True)
    made = p.ad.test_cmd(p.dir, p.at(snap), outfile, select=select, cover=cover)
    if made is None:
        return None
    p.ad.prepare(p.at(snap))
    r = behavior.run_cmd(made[0], p.at(snap), budget, env=made[1])
    outcomes, broken = p.ad.parse_tests(r["out"], outfile, p.at(snap))
    return dict(outcomes=outcomes, broken=sorted(broken), truncated=r["truncated"], s=r["s"],
                tail=r["out"][-400:] if not outcomes else "")


def test_leg(p: Proj, sha: str, changes, budget: float, stats: dict, compile_broken: bool = False) -> list[Diag]:
    ad, root = p.ad, p.root
    cdir = behavior.cache_dir(root, sha)
    mine = p.changes(changes)
    status = {rel: s for s, rel in mine}
    withheld = {rel for s, rel in mine if _test_side(ad, s, rel)}
    code = [(s, rel) for s, rel in mine if rel not in withheld and not rel.endswith(DOC_SUFFIXES)]
    if not code:
        return []                       # only tests changed: there is no changed code to hold them against
    owned = [(s, rel) for s, rel in code if ad.owns(rel)]
    is_test = ad.is_test
    arel = next((rel for s, rel in owned + code if s != "D"), code[0][1])
    hunks = sorted(_changed_lines(p, arel, status[arel])) if status[arel] != "D" else []
    anchor, aline = p.out(arel), (hunks[0] if hunks else 1)
    if ad.test_cmd(p.dir, p.dir, cdir / "probe.out") is None:
        stats.setdefault("languages", {}).setdefault(p.label(ad.name), dict(level=0))
        return []                       # the compiler leg is all this language has here
    info = stats.setdefault("languages", {}).setdefault(p.label(ad.name), dict(level=2 if ad.covers(p.dir) else 1))
    diags: list[Diag] = []

    def fresh_base():
        return behavior._fresh_copy(behavior.snapshot_base(root, sha), cdir / f"base_run_{p.slug}")

    key = hashlib.sha1(ad.env_key(p.dir).encode()).hexdigest()[:10]
    cfile = cdir / f"tests_{p.slug}_{key}.json"
    base = json.loads(cfile.read_text()) if cfile.exists() else None
    if base is None or (base["truncated"] and budget > base.get("budget", 0)):
        base = _run_tests(p, fresh_base(), "b", budget)
        if base is None:
            return []
        base["budget"] = budget
        # Tests that could not be built or loaded at HEAD point at the environment (dependencies
        # not installed yet). Do not hold on to that picture.
        if base["outcomes"] and not base["broken"]:
            cfile.write_text(json.dumps(base))
        info["base_cached"] = False
    else:
        info["base_cached"] = True
    info.update(tests=len(base["outcomes"]), base_seconds=base["s"])
    # Whatever the runner ran as a test file at HEAD is a test file, whatever its name (spec/cart.js).
    ran_as_test = {ad.scope(t) for t in base["outcomes"]} | set(base["broken"])
    if any(rel in ran_as_test for _, rel in code):
        def is_test(rel):
            return ad.is_test(rel) or rel in ran_as_test
        withheld |= {rel for s, rel in mine if rel in ran_as_test and s != "A"}
        code = [(s, rel) for s, rel in code if rel not in withheld]
        owned = [(s, rel) for s, rel in code if ad.owns(rel)]
        if not code:
            return []
        arel = next((rel for s, rel in owned + code if s != "D"), code[0][1])
        hunks = sorted(_changed_lines(p, arel, status[arel])) if status[arel] != "D" else []
        anchor, aline = p.out(arel), (hunks[0] if hunks else 1)
    if not base["outcomes"] and not owned:
        return []                       # a data file changed where this language has no tests
    if base["truncated"]:
        diags.append(Diag("note", anchor, 1, f"기준 버전 테스트가 예산 {base.get('budget', budget):.0f}초 안에 끝나지 "
                          "않았다. 결과는 부분적이다", symbol=f"<budget-base-{p.slug}>"))
    if base["broken"]:
        diags.append(Diag("note", anchor, 1, f"기준 버전에서도 빌드하거나 불러오지 못한 테스트가 있다: "
                          f"{', '.join(base['broken'][:4])}. 이 테스트들은 증거로 쓰지 못한다",
                          symbol=f"<broken-base-{p.slug}>"))
    if not base["outcomes"]:
        tail = " ".join(base.get("tail", "").split())[-160:]
        return diags + [Diag("note", anchor, 1, "기준 버전에서 실행된 테스트가 없다. " + tail, symbol=f"<no-tests-{p.slug}>")]

    head = behavior.snapshot_head(root, sha, changes, {p.out(rel) for rel in withheld}, name=f"head_{p.slug}")
    cover = cdir / f"{p.slug}.cover" if ad.covers(p.dir) else None
    if cover is not None:
        shutil.rmtree(cover, ignore_errors=True) if cover.is_dir() else cover.unlink(missing_ok=True)
    # Tests inside code files (Rust): the copy gets HEAD's test modules back, so that what runs is
    # the tests as they were. If those no longer build against the changed code, the change's own
    # tests run instead, and that they had to is a question for a person.
    asked_about, inline_touched = set(), set()
    swapped = ad.keep_old_tests(p.at(head), {rel: show_head(root, p.out(rel)) for s, rel in mine
                                             if s == "M" and rel.endswith(ad.suffixes) and rel not in withheld}) \
        if ad.inline_tests else []
    h = _run_tests(p, head, "h", budget, cover=cover)
    if swapped and not h["truncated"] and not h["outcomes"]:
        head = behavior.snapshot_head(root, sha, changes, {p.out(rel) for rel in withheld}, name=f"head_{p.slug}")
        h = _run_tests(p, head, "h", budget, cover=cover)
        diags.append(Diag("pinned", p.out(swapped[0]), 1, "변경 전의 단위 테스트가 변경 뒤 코드로는 빌드되지 않고, 이 변경은 "
                          "그 테스트도 고쳤다. 변경이 고친 테스트로 실행했다. 의도한 동작 변경인지는 사람이 확인해야 한다",
                          symbol=f"<inline-tests-{p.slug}>", at_line=False, detail=[p.out(rel) for rel in swapped[:8]],
                          files=[p.out(rel) for rel in swapped]))
        asked_about, swapped = set(swapped), []
    info["head_seconds"] = h["s"]
    if swapped:
        info["old_inline_tests"] = len(swapped)
    if ad.inline_tests:
        # Where HEAD's tests could not be put back (two test modules, tests in a file of their
        # own, a test outside any module, a deleted file), the change's own tests ran in their
        # place. Say which pre-change tests the change edited or removed: they proved nothing here.
        for s_, rel in mine:
            if s_ == "A" or rel in swapped or rel in asked_about or not rel.endswith(ad.suffixes) or rel in withheld:
                continue
            was = ad.tests_in_code(show_head(root, p.out(rel)) or "")
            now = ad.tests_in_code(_read(p.dir, rel) or "") if s_ != "D" else {}
            touched = sorted(t for t in was if now.get(t) != was[t])
            if touched:
                inline_touched |= set(touched)
                gone = [t for t in touched if t not in now]
                diags.append(Diag("integrity", p.out(rel), 1, f"코드 파일 안의 변경 전 테스트 {len(touched)}개를 이 변경이 "
                                  f"고치거나 지웠고(지움 {len(gone)}개), 변경 전의 것으로는 실행하지 못했다: "
                                  f"{', '.join(touched[:3])}", symbol="<inline-tests>", detail=touched[:8], at_line=False))
    if h["truncated"]:
        diags.append(Diag("note", anchor, 1, f"변경 버전 테스트가 예산 {budget:.0f}초 안에 끝나지 않았다. 결과는 부분적이다",
                          symbol=f"<budget-head-{p.slug}>"))
    aborted = not h["truncated"] and not h["outcomes"] and not h["broken"]
    broken = set(h["broken"])
    failing, vanished = set(), set()
    for t, o in base["outcomes"].items():
        if o != "passed":
            continue
        ho = h["outcomes"].get(t)
        if ho == "failed" or (ho is None and (aborted or ad.scope(t) in broken)):
            failing.add(t)
        elif ho is None and not h["truncated"]:
            vanished.add(t)

    # The compiler leg already reported that the changed code does not build. Tests that could not
    # run for that reason are its consequence, not a second finding.
    if compile_broken and failing:
        unbuilt = {t for t in failing if h["outcomes"].get(t) is None}
        if unbuilt:
            failing -= unbuilt
            info["unbuilt_tests"] = len(unbuilt)
            diags.append(Diag("note", anchor, 1, f"컴파일 오류 때문에 변경 전 테스트 {len(unbuilt)}개를 변경 버전에서 "
                              "실행하지 못했다. 이 테스트들에는 결과가 없다", symbol=f"<unbuilt-{p.slug}>"))

    # A failure counts only if it reproduces (see SPEC, "재현되는 실패만 센다").
    in_suite_only = set()
    if failing and not aborted:
        small = max(10.0, budget / 3)
        hc = _run_tests(p, head, "hc", small, select=sorted(failing))["outcomes"]
        bc = _run_tests(p, fresh_base(), "bc", small, select=sorted(failing))["outcomes"]
        alone = {t for t in failing if hc.get(t) == "passed" and bc.get(t) != "failed"}
        cleared = alone | {t for t in failing if bc.get(t) == "failed"}
        if alone and not h["truncated"] and h["s"] <= small:
            hs = _run_tests(p, head, "hs", small)
            if not hs["truncated"]:
                in_suite_only = {t for t in alone if hs["outcomes"].get(t) == "failed"}
        cleared -= in_suite_only
        if cleared:
            failing -= cleared
            info["unsteady_tests"] = len(cleared)
            shown = ", ".join(t.split("::", 1)[-1] for t in sorted(cleared)[:3]) + (" 외" if len(cleared) > 3 else "")
            diags.append(Diag("note", anchor, 1, f"변경 전 테스트 {len(cleared)}개가 한 번 실패했지만 다시 실행하니 "
                              f"재현되지 않았다: {shown}. 차단하지 않는다", symbol=f"<unsteady-{p.slug}>",
                              detail=sorted(cleared)[:8]))
    shutil.rmtree(cdir / f"base_run_{p.slug}", ignore_errors=True)

    test_changes = {rel: (s, show_head(root, p.out(rel)) if s != "A" else None, _read(p.dir, rel) if s != "D" else None)
                    for s, rel in mine if is_test(rel) or (ad.inline_tests and rel.endswith(ad.suffixes))}
    groups = defaultdict(list)
    for t in sorted(failing):
        groups[("pinned" if ad.touched(t, test_changes) else "regress", ad.scope(t))].append(t)
    for (kind, scope), tests in groups.items():
        shown = ", ".join(t.split("::", 1)[-1] for t in tests[:3]) + (" 외" if len(tests) > 3 else "")
        if kind == "regress":
            msg = f"변경 전 테스트 {len(tests)}개가 실패한다: {shown}"
        else:
            msg = (f"변경 전 테스트 {len(tests)}개가 실패하고, 이 변경은 그 테스트(또는 테스트가 기대는 코드)도 "
                   f"고쳤다: {shown}. 의도한 동작 변경인지는 사람이 확인해야 한다")
        detail = tests[:8]
        if scope in broken:
            detail = detail + ["변경 버전의 코드로는 이 테스트들을 빌드하거나 불러오지 못한다"]
        if any(t in in_suite_only for t in tests):
            detail = detail + ["단독으로 실행하면 통과하는 테스트가 있다. 다른 테스트 뒤에 실행될 때만 실패한다"]
        if aborted:
            detail = detail + ["변경 버전에서 테스트가 하나도 실행되지 않았다: " + " ".join(h["tail"].split())[-200:]]
        related = []
        for t in tests[:3]:
            loc = ad.locate(p.dir, t)
            if loc:
                related.append(dict(file=p.out(loc[0]), line=loc[1], message=f"실패한 변경 전 테스트 {t.split('::', 1)[-1]}"))
        diags.append(Diag(kind, anchor, aline, msg, symbol=f"{p.out(scope)}#tests", detail=detail, related=related,
                          at_line=False, files=sorted({p.out(rel) for s_, rel in code if s_ != "D"} |
                                                      {p.out(loc[0]) for loc in (ad.locate(p.dir, t) for t in tests) if loc})))
    info.update(failing=len(failing))
    # Every pre-change test of a file or package is gone from the changed run, though the run went
    # through: the change switched them off (a deleted module, a build setting). That is evidence
    # removed, not a detail.
    vanished = {t for t in vanished if t.split("::")[-1] not in inline_touched}     # already asked about above
    ran_now = {ad.scope(t) for t in h["outcomes"]}
    lost_scopes = sorted({ad.scope(t) for t in vanished} - ran_now)
    if lost_scopes and h["outcomes"]:
        lost = sorted(t for t in vanished if ad.scope(t) in lost_scopes)
        vanished -= set(lost)
        diags.append(Diag("integrity", anchor, 1, f"변경 전 테스트 {len(lost)}개가 변경 버전에서는 통째로 실행되지 않는다 "
                          f"({', '.join(lost_scopes[:3])}). 테스트를 끄거나 지운 변경인지 사람이 확인해야 한다",
                          symbol=f"<scope-gone-{p.slug}>", detail=lost[:8], at_line=False,
                          files=sorted({p.out(rel) for s_, rel in mine})))
    if vanished:
        shown = ", ".join(t.split("::", 1)[-1] for t in sorted(vanished)[:3]) + (" 외" if len(vanished) > 3 else "")
        diags.append(Diag("note", anchor, 1, f"변경 전 테스트 {len(vanished)}개가 변경 버전에서는 실행되지 않았다: {shown}. "
                          "이름이 입력에 따라 정해지는 테스트이거나 실행이 중간에 끝났다. 이 테스트들에는 결과가 없다",
                          symbol=f"<vanished-{p.slug}>", detail=sorted(vanished)[:8]))

    # level 2: which changed lines did the pre-change tests execute
    files = {rel for s, rel in owned if s != "D" and rel.endswith(ad.suffixes)}
    cov = ad.uncovered(cover, p.at(head), files) if cover is not None and not aborted and h["outcomes"] else None
    if cov is not None:
        for rel in sorted(files):
            missed = sorted(_changed_lines(p, rel, status[rel]) & cov.get(rel, (set(), set()))[1])
            if missed:
                some = ", ".join(map(str, missed[:6])) + (" 외" if len(missed) > 6 else "")
                diags.append(Diag("unverified", p.out(rel), missed[0], f"고친 줄 {len(missed)}개를 변경 전 테스트가 "
                                  f"실행하지 않았다 (줄 {some}). 이 줄들의 동작에는 증거가 없다", symbol="<lines>"))
        info["coverage"] = True
    return diags


def check(root: Path, sha: str, changes, budget: float, stats: dict, full: bool, held: list | None = None) -> list[Diag]:
    """held: a list means nothing of the project may be executed; what was left out is appended to it."""
    projs = projects(root, changes)
    diags = fast(root, changes, projs)
    if not full:
        return diags
    broken = {d.file for d in diags if d.kind == "syntax"}
    legs = [(p, True) for p in projs]
    legs += [(Proj(ad, root, ""), False) for ad in CHECK_ONLY
             if any(ad.owns(path) for _, path in changes) and ad.detect(root)]
    for p, with_tests in legs:
        if any((rel := p.inside(f)) is not None and p.ad.owns(rel) for f in broken):
            continue                    # it does not parse: the compiler and the tests have nothing to add
        try:
            if held is not None and p.ad.runs_code(p.dir):
                held.append(p.label(p.ad.tool))             # a compiler that runs the project's build code
                found = []
            else:
                found = compiler_leg(p, sha, changes, budget, stats)
            diags += found
            if with_tests and held is not None:
                if p.ad.test_cmd(p.dir, p.dir, behavior.cache_dir(root, sha) / "probe.out") is not None:
                    held.append(p.label(f"{p.ad.name} 테스트"))
            elif with_tests:
                diags += test_leg(p, sha, changes, budget, stats,
                                  compile_broken=any(d.kind == "compile" for d in found))
        except Exception as e:          # the check must never break the editor or the agent
            diags.append(Diag("note", changes[0][1], 1, f"{p.label(p.ad.name)} 검사 중 오류: {e!r}"[:300],
                              symbol=f"<error-{p.slug}>"))
    return diags
