"""How much a finding weighs, and for whom.

Every kind of finding is a rule with a level:

    off        not reported
    advise     shown, with what to do about it; stops nothing            (gate inform)
    restrict   someone answerable must lift it; an agent cannot          (gate confirm)
    enforce    nothing passes until it is fixed; no exception lifts it   (gate block)

Levels come from `evc.toml` **as committed at HEAD**. A change cannot loosen the rules it is
judged by, for the same reason it cannot pass by editing its own tests: an edit to evc.toml in the
working tree takes effect with the commit that carries it, and until then a loosening edit is
itself a finding (kind `policy`).

Who is working decides the profile: a hook means an agent, the editor and the command line mean a
person, `--profile ci` a pipeline. A stricter profile may be asked for at run time; a laxer one
may not (the level used is the stricter of the two).

An exception lives in the code, with its reason:

    conn = pool.acquire()   # evc: allow(leak) the pool owns it; released when the request ends

It lifts an `advise` or `restrict` finding on that line. Adding one is a `policy` finding that a
person confirms. Nothing lifts `enforce`.
"""
from __future__ import annotations

import datetime
import fnmatch
import hashlib
import io
import os
import re
import subprocess
import tokenize
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .gitio import show_head
from .model import Diag

LEVELS = ["off", "advise", "restrict", "enforce"]
PROFILES = ("human", "agent", "ci")
FILE = "evc.toml"

# kind -> default level per profile, lowest level it can be set to, name in the plan
RULES = {
    "syntax":     dict(human="enforce", agent="enforce", ci="enforce", floor="off"),
    "compile":    dict(human="enforce", agent="enforce", ci="enforce", floor="off"),
    "regress":    dict(human="enforce", agent="enforce", ci="enforce", floor="off"),
    "crash":      dict(human="enforce", agent="enforce", ci="enforce", floor="off"),
    "leak":       dict(human="restrict", agent="enforce", ci="enforce", floor="off", alias="R2"),
    "pinned":     dict(human="restrict", agent="restrict", ci="restrict", floor="off"),
    "integrity":  dict(human="restrict", agent="restrict", ci="restrict", floor="off"),
    "policy":     dict(human="restrict", agent="restrict", ci="restrict", floor="restrict", alias="R11"),
    "changed":    dict(human="advise", agent="advise", ci="advise", floor="off"),
    "growth":     dict(human="advise", agent="advise", ci="advise", floor="off", alias="R3"),
    "unverified": dict(human="advise", agent="advise", ci="advise", floor="off"),
    "suspect":    dict(human="advise", agent="advise", ci="advise", floor="off"),
}
ALIASES = {r["alias"]: k for k, r in RULES.items() if "alias" in r}
PLANNED = {"R1", "R4", "R5", "R6", "R7", "R8", "R9", "R10"}        # named in the plan, not built yet
DEFAULT_RESOURCES = dict(memory_growth=dict(ratio=1.5, bytes=100_000))
ALLOW = re.compile(r"(?:#|//)\s*evc:\s*allow\(([^)]*)\)\s*(.*?)\s*$")
COMMENT_ONLY = re.compile(r"^\s*(?:#|//)")
TEXT_SUFFIXES = (".py", ".pyi", ".go", ".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs",
                 ".rs", ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx", ".java")
UNTIL = re.compile(r"^until=(\S+)\s*")

# What evc itself may run of the project while checking it, from least to most restrained.
#   run       the pre-change tests, the contracts, the compilers
#   static    nothing of the project is executed: no tests, no contracts, and no compiler that
#             runs the project's own build code (cargo). What was not run is said, never passed.
#   isolated  like run, but only inside an isolation provider. There is none yet, so everything
#             that would execute project code is held.
EXECUTION = ["run", "static", "isolated"]


def rank(level: str) -> int:
    return LEVELS.index(level)


def stricter(a: str, b: str) -> str:
    return a if rank(a) >= rank(b) else b


def _kind(name: str):
    return name if name in RULES else ALIASES.get(name)


@dataclass
class Policy:
    rules: dict = field(default_factory=dict)          # kind -> level, for everyone
    profiles: dict = field(default_factory=dict)       # profile -> {kind: level}
    overrides: list = field(default_factory=list)      # [{paths, profile, levels}]
    resources: dict = field(default_factory=lambda: {k: dict(v) for k, v in DEFAULT_RESOURCES.items()})
    problems: list = field(default_factory=list)       # what in the file could not be used
    source: str = "기본값 (HEAD에 evc.toml 없음)"
    execution: str = "run"                             # see EXECUTION

    def level(self, kind: str, path: str, profile: str) -> str:
        rule = RULES.get(kind)
        if rule is None:
            return "advise"                             # notes: always shown, never weighed
        lv = rule[profile]
        lv = self.rules.get(kind, lv)
        lv = self.profiles.get(profile, {}).get(kind, lv)
        for ov in self.overrides:
            if ov["profile"] in (None, profile) and kind in ov["levels"] and \
                    any(fnmatch.fnmatch(path, g) for g in ov["paths"]):
                lv = ov["levels"][kind]
        return stricter(lv, rule["floor"])


def _levels(table, where: str, problems: list) -> dict:
    out = {}
    if not isinstance(table, dict):
        problems.append(f"{where}: 표가 아니다. 쓰지 않는다")
        return out
    for name, value in table.items():
        kind = _kind(name)
        if kind is None:
            problems.append(f"{where}: {name} 은(는) " + ("아직 구현되지 않은 규칙이다" if name in PLANNED else "모르는 규칙이다"))
        elif value not in LEVELS:
            problems.append(f"{where}: {name} = {value!r} 는 단계가 아니다 ({', '.join(LEVELS)} 가운데 하나)")
        elif kind in out and out[kind] != value:
            problems.append(f"{where}: {kind} 이(가) 두 이름으로 다르게 적혔다. 더 엄격한 쪽을 쓴다")
            out[kind] = stricter(out[kind], value)
        else:
            out[kind] = value
    return out


def parse(text: str | None, source: str = FILE) -> Policy:
    """Never raises: whatever in the file cannot be used is listed in `problems` and left out."""
    if text is None:
        return Policy()
    pol = Policy(source=source)
    try:
        data = tomllib.loads(text.lstrip("\ufeff"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError, ValueError, RecursionError) as e:
        pol.problems.append(f"{FILE} 을 읽을 수 없다: {e}. 기본값을 쓴다")
        if re.search(r"^\s*\[?\s*execution\b", text, re.M):
            # The file meant to say what may be run and cannot be read: that is not permission to run.
            pol.execution = EXECUTION[-1]
            pol.problems.append("읽을 수 없는 파일에 [execution] 이 있다. 실행 범위는 가장 좁게 본다")
        return pol
    try:
        _fill(pol, data)
    except Exception as e:                                   # a shape nobody thought of: say so, keep what was read
        pol.problems.append(f"{FILE} 의 일부를 읽지 못했다: {e!r}")
    return pol


def _fill(pol: Policy, data: dict):
    for key in data:
        if key not in ("rules", "profile", "override", "resources", "execution"):
            pol.problems.append(f"[{key}]: 모르는 항목이다. rules, profile, override, resources, execution 가운데 하나여야 한다")
    ex = data.get("execution")
    if ex is not None:
        mode = ex.get("mode") if isinstance(ex, dict) else None
        if mode in EXECUTION:
            pol.execution = mode
        else:
            # A scope that cannot be read is not permission to run: the most restrained one holds.
            pol.execution = EXECUTION[-1]
            pol.problems.append(f"[execution] mode = {mode!r} 는 쓸 수 없다 ({', '.join(EXECUTION)} 가운데 하나). "
                                "읽지 못한 실행 범위는 가장 좁게 본다")
    if "rules" in data:
        pol.rules = _levels(data["rules"], "[rules]", pol.problems)
    profiles = data.get("profile", {})
    if not isinstance(profiles, dict):
        pol.problems.append("[profile]: 표가 아니다. 쓰지 않는다")
        profiles = {}
    for name, table in profiles.items():
        if name not in PROFILES:
            pol.problems.append(f"[profile.{name}]: 모르는 프로필이다 ({', '.join(PROFILES)} 가운데 하나)")
        else:
            pol.profiles[name] = _levels(table, f"[profile.{name}]", pol.problems)
    overrides = data.get("override", [])
    if not isinstance(overrides, list):
        pol.problems.append("[[override]]: 목록이 아니다. 쓰지 않는다")
        overrides = []
    for ov in overrides:
        if not isinstance(ov, dict) or not isinstance(ov.get("paths"), list) or not ov["paths"] \
                or not all(isinstance(g, str) and g for g in ov["paths"]):
            pol.problems.append("[[override]]: paths 가 없거나 문자열 목록이 아닌 항목이 있다. 그 항목은 쓰지 않는다")
            continue
        profile = ov.get("profile")
        if profile is not None and profile not in PROFILES:
            pol.problems.append(f"[[override]] {', '.join(ov['paths'])}: 모르는 프로필 {profile!r}. 그 항목은 쓰지 않는다")
            continue
        levels = _levels({k: v for k, v in ov.items() if k not in ("paths", "profile")},
                         f"[[override]] {', '.join(ov['paths'])}", pol.problems)
        pol.overrides.append(dict(paths=sorted(ov["paths"]), profile=profile, levels=levels))
    res = data.get("resources", {})
    if not isinstance(res, dict):
        pol.problems.append("[resources]: 표가 아니다. 쓰지 않는다")
        res = {}
    for key in res:
        if key != "memory_growth":
            pol.problems.append(f"[resources] {key}: 모르는 항목이다")
    mg = res.get("memory_growth")
    if mg is not None and not isinstance(mg, dict):
        pol.problems.append(f"[resources] memory_growth = {mg!r} 는 쓸 수 없다. {{ ratio = 1.5, bytes = 100000 }} 꼴이어야 한다")
    elif mg:
        for key, kind in (("ratio", (int, float)), ("bytes", int)):
            v = mg.get(key)
            if isinstance(v, kind) and not isinstance(v, bool) and v == v and v > 0:
                pol.resources["memory_growth"][key] = v
            elif key in mg:
                pol.problems.append(f"[resources] memory_growth.{key} = {v!r} 는 쓸 수 없는 값이다")


def at_head(root: Path) -> Policy:
    return parse(show_head(root, FILE), source=f"HEAD의 {FILE}")


def _base(pol: Policy, kind: str, profile: str) -> str:
    """The level before any path rule."""
    rule = RULES[kind]
    lv = pol.profiles.get(profile, {}).get(kind, pol.rules.get(kind, rule[profile]))
    return stricter(lv, rule["floor"])


def loosened(head: Policy, now: Policy) -> list[str]:
    """In what `now` is laxer than `head`. Where it cannot be shown that a path rule is equal or
    stricter, it counts as laxer: globs are not sampled or solved."""
    out = []
    for kind in RULES:
        for p in PROFILES:
            a, b = _base(head, kind, p), _base(now, kind, p)
            if rank(b) < rank(a):
                out.append(f"{kind} ({p}): {a} → {b}")

    def key(ov):
        return (tuple(ov["paths"]), ov["profile"], tuple(sorted(ov["levels"].items())))

    had, has = [key(o) for o in head.overrides], [key(o) for o in now.overrides]
    for ov in now.overrides:
        if key(ov) in had:
            continue                                          # this very rule was in force at HEAD
        for kind, lv in ov["levels"].items():
            for p in ([ov["profile"]] if ov["profile"] else PROFILES):
                # the strictest HEAD could give any path for this kind: its base, or a path rule of its own
                top = _base(head, kind, p)
                for old in head.overrides:
                    if kind in old["levels"] and old["profile"] in (None, p):
                        top = stricter(top, old["levels"][kind])
                if rank(lv) < rank(top):
                    out.append(f"새 경로 규칙 {', '.join(ov['paths'])}: {kind} ({p}) = {lv} (HEAD에서는 {top}까지)")
    for ov in head.overrides:
        if key(ov) in has:
            continue
        for kind, lv in ov["levels"].items():
            for p in ([ov["profile"]] if ov["profile"] else PROFILES):
                if rank(lv) > rank(_base(now, kind, p)):
                    out.append(f"없어진 경로 규칙 {', '.join(ov['paths'])}: {kind} ({p}) 는 {lv} 였다")
    if sorted(had) == sorted(has) and had != has:
        out.append("경로 규칙의 순서가 바뀌었다 (뒤의 것이 이긴다)")
    if EXECUTION.index(now.execution) < EXECUTION.index(head.execution):
        out.append(f"execution.mode: {head.execution} → {now.execution}")
    hm, nm = head.resources["memory_growth"], now.resources["memory_growth"]
    for k in ("ratio", "bytes"):
        if nm[k] > hm[k]:
            out.append(f"memory_growth.{k}: {hm[k]} → {nm[k]}")
    return out


STRING = re.compile(r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`''')


def comment_lines(path: str, text: str) -> dict:
    """{line number: the comment on it}, for comments that carry `evc:`. A string that merely
    contains such text is not a comment: Python is tokenized, other languages have their string
    literals blanked first."""
    out = {}
    if "evc:" not in text:
        return out
    if path.endswith((".py", ".pyi")):
        try:
            for tok in tokenize.generate_tokens(io.StringIO(text).readline):
                if tok.type == tokenize.COMMENT and "evc:" in tok.string:
                    out[tok.start[0]] = tok.string
            return out
        except (tokenize.TokenError, SyntaxError, IndentationError):
            out = {}
    for n, line in enumerate(text.splitlines(), 1):
        bare = STRING.sub(lambda m: " " * len(m.group(0)), line)
        at = bare.find("//") if not path.endswith((".py", ".pyi")) else bare.find("#")
        if at >= 0 and "evc:" in line[at:]:
            out[n] = line[at:]
    return out


def today() -> str:
    """Today, or a later day given in EVC_TODAY (to see what a future date will bring back). An
    earlier day is not taken: the environment must not be able to revive an exception that ran out."""
    real = datetime.date.today().isoformat()
    try:
        asked = datetime.date.fromisoformat(os.environ.get("EVC_TODAY", "")).isoformat()
    except ValueError:
        return real
    return max(real, asked)


def _allows(comment: str):
    """(kinds, reason, until) of an exception comment, or None. `until` is "" for an exception
    without an end, an ISO date, or "?" for an end date that cannot be read."""
    m = ALLOW.search(comment or "")
    if not m:
        return None
    kinds = {k for k in (_kind(x.strip()) for x in m.group(1).split(",")) if k}
    reason, until = m.group(2).strip(), ""
    u = UNTIL.match(reason)
    if u:
        reason = reason[u.end():].strip()
        try:
            until = datetime.date.fromisoformat(u.group(1)).isoformat()
        except ValueError:
            until = "?"
    return kinds, reason, until


def execution(pol: Policy, asked: str | None = None) -> str:
    """The scope in force: the more restrained of the project's and the caller's. What the caller
    asks for and cannot be read is the most restrained."""
    scope = pol.execution
    for want in (asked, os.environ.get("EVC_EXECUTION")):     # each can narrow; neither can undo the other
        if want:
            scope = max(scope, want if want in EXECUTION else EXECUTION[-1], key=EXECUTION.index)
    return scope


def _lines(root: Path, cache: dict, path: str):
    """(the file's lines, its exception comments by line)."""
    if path not in cache:
        try:
            text = (root / path).read_text(errors="replace")
        except OSError:
            text = ""
        cache[path] = (text.splitlines(), comment_lines(path, text))
    return cache[path]


def _covered(lines: list, comments: dict, n: int) -> str:
    """The code an exception comment on line n covers: the rest of its own line, or, for a comment
    alone on its line, the next line of code."""
    here = lines[n - 1]
    own = here[:len(here) - len(comments[n])].strip() if here.rstrip().endswith(comments[n].rstrip()) else ""
    if own:
        return own
    for later in lines[n:]:
        if later.strip() and not COMMENT_ONLY.match(later):
            return later.strip()
    return ""


def exceptions_in(path: str, text: str) -> list:
    """[(line, kinds, reason, comment text, covered code)] for every exception comment in a file."""
    comments = comment_lines(path, text)
    lines = text.splitlines()
    out = []
    for n in sorted(comments):
        got = _allows(comments[n])
        if got:
            out.append((n, got[0], got[1], comments[n].strip(), _covered(lines, comments, n)))
    return out


def _exception_for(root: Path, cache: dict, d: Diag):
    """The exception comment that covers this finding: on its line, or alone on the line above.
    (line, "") if it holds; (line, why) if there is one that no longer does; None if there is none."""
    if not d.file.endswith(TEXT_SUFFIXES):
        return None                      # a heading in a README is not an exception comment
    lines, comments = _lines(root, cache, d.file)
    for n in (d.line, d.line - 1):
        if n in comments and (n == d.line or COMMENT_ONLY.match(lines[n - 1])):
            got = _allows(comments[n])
            if got and d.kind in got[0] and got[1]:
                if got[2] == "?":
                    return n, "이 줄의 예외는 until= 날짜를 읽을 수 없어 쓰지 않는다 (YYYY-MM-DD)"
                if got[2] and got[2] < today():
                    return n, f"이 줄의 예외는 {got[2]}에 만료됐다. 더는 가리지 못한다"
                return n, ""
    return None


def new_exceptions(root: Path, changes) -> list[Diag]:
    """Exceptions this change adds. An exception is a comment together with the code it covers: the
    same comment over different code is a new exception, and so is a second copy of an existing one.
    What HEAD had is read from HEAD, not from a diff, so that nothing in the working tree (a
    .gitattributes line) can hide an addition."""
    # what the files this change removes had: a renamed file takes its exceptions along
    gone = []
    for status, path in changes:
        if status == "D" and path.endswith(TEXT_SUFFIXES):
            gone += [(c, code) for _, _, _, c, code in exceptions_in(path, show_head(root, path) or "")]
    out = []
    for status, path in changes:
        if status == "D" or not path.endswith(TEXT_SUFFIXES):
            continue
        try:
            text = (root / path).read_text(errors="replace")
        except OSError:
            continue
        now = exceptions_in(path, text)
        if not now:
            continue
        base = show_head(root, path) if status == "M" else None
        before = [(c, code) for _, _, _, c, code in exceptions_in(path, base or "")] if base is not None else gone
        seen = {}
        for n, kinds, reason, comment, code in now:
            if (comment, code) in before:
                before.remove((comment, code))               # this exception, over this code, was there
                continue
            k = seen[(comment, code)] = seen.get((comment, code), 0) + 1
            mark = hashlib.sha1(f"{comment}|{code}|{k}".encode()).hexdigest()[:8]
            over = f" 가리는 코드: {code[:80]}" if code else ""
            if not kinds:
                out.append(Diag("policy", path, n, "예외 주석이 가리키는 규칙을 알 수 없다. 적용되지 않는다", symbol=f"allow:{mark}"))
            elif not reason:
                out.append(Diag("policy", path, n, f"이유 없는 예외 주석은 적용되지 않는다: allow({', '.join(sorted(kinds))})",
                                symbol=f"allow:{mark}"))
            else:
                out.append(Diag("policy", path, n, f"이 변경이 예외를 새로 만든다: allow({', '.join(sorted(kinds))}) {reason}.{over}",
                                symbol=f"allow:{mark}",
                                detail=["예외는 주석과 그것이 가리는 코드의 짝이다. 같은 주석이라도 가리는 코드가 달라지면 새 예외다",
                                        "예외는 그 줄의 조언·제한 단계 발견을 가린다. 강제 단계는 가리지 못한다"]))
    return out


def _versions(root: Path):
    """The policy file as it is in the index and in the working tree (None where it does not exist).
    A loosening that is staged counts even if the working tree was put back: the next commit carries it."""
    try:
        work = (root / FILE).read_text(errors="replace") if (root / FILE).is_file() else None
    except OSError:
        work = None
    r = subprocess.run(["git", "--no-optional-locks", "-C", str(root), "show", f":{FILE}"], capture_output=True, text=True,
                       errors="replace")
    return [("index", r.stdout if r.returncode == 0 else None), ("작업 트리", work)]


def apply(root: Path, changes, diags: list[Diag], entry: str, asked: str | None, pol: Policy | None = None):
    """Give every finding its level for whoever is working. Returns (findings, what was done)."""
    pol = pol or at_head(root)
    asked = asked if asked in PROFILES else None
    info = dict(profile=asked or entry, source=pol.source, suppressed=0, off=0)
    extra = [Diag("note", FILE, 1, p, symbol=f"<policy-{i}>") for i, p in enumerate(pol.problems)]

    if any(path == FILE for _, path in changes):
        worse, unusable = [], []
        for where, text in _versions(root):
            now = parse(text, source=where)
            worse += [w for w in loosened(pol, now) if w not in worse]
            unusable += [p for p in now.problems if p not in pol.problems and p not in unusable]
        if worse:
            shown = worse[:12] + ([f"외 {len(worse) - 12}곳"] if len(worse) > 12 else [])
            extra.append(Diag("policy", FILE, 1, f"이 변경이 규칙을 낮춘다 ({len(worse)}곳). 지금 검사에는 HEAD의 규칙이 적용된다",
                              # every entry counts towards what a person acknowledges, shown or not
                              symbol="<loosened:" + hashlib.sha1("|".join(worse).encode()).hexdigest()[:8] + ">",
                              detail=shown, at_line=False))
        else:
            extra.append(Diag("note", FILE, 1, f"{FILE} 의 변경은 commit한 뒤부터 적용된다", symbol="<policy-pending>"))
        extra += [Diag("note", FILE, 1, f"고친 {FILE} 에 쓸 수 없는 항목이 있다: {p}", symbol=f"<policy-new-{i}>")
                  for i, p in enumerate(unusable)]
    extra += new_exceptions(root, changes)

    def level_of(d: Diag) -> str:
        # A finding about the change as a whole (a failing test, something left behind) is shown at one
        # place but concerns every file it names: the strictest level among them holds, so that
        # touching a file under a lax path rule cannot soften it.
        lv = "off"
        for f in [d.file, *d.files]:
            lv = stricter(lv, pol.level(d.kind, f, entry))
            if asked:
                lv = stricter(lv, pol.level(d.kind, f, asked))
        return lv

    out, cache = [], {}
    for d in diags + extra:
        if d.kind not in RULES:
            out.append(d)                                   # notes
            continue
        lv = level_of(d)
        if lv == "off":
            info["off"] += 1
            continue
        if d.kind != "policy" and lv != "enforce" and d.at_line:
            exc = _exception_for(root, cache, d)
            if exc and not exc[1]:
                info["suppressed"] += 1
                continue
            if exc:                                         # an exception that ran out: say why this is back
                d.detail = [*d.detail, exc[1]]
                info["expired"] = info.get("expired", 0) + 1
        d.level = lv
        out.append(d)
    return out, info
