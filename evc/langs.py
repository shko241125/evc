"""Language adapters: what evc needs to know about a language to check a change in it.

Three levels of evidence, each needing more from the language:

  level 1  the language's own compiler or type checker, run before and after the change (only
           what the change introduced is reported), and the pre-change tests, run before and after
  level 2  + which changed lines the pre-change tests executed
  level 3  + every call of a changed function compared, input by input (evc/behavior.py)

  Python      level 3 (engine.py, behavior.py); the type checker leg here, if mypy is at hand
  Go          level 2
  JavaScript  level 2 with `node --test`, level 1 with vitest or jest (TypeScript included)
  Rust        level 1 (a Cargo project: cargo check, cargo test)
  C, C++      the compiler leg only, one translation unit at a time (gcc, g++)
  Java        the compiler leg only, the changed files and those that name them (javac)

An adapter only builds commands and reads their output, for one project directory (the directory
that holds go.mod, package.json or Cargo.toml; a repository may hold several). C, C++ and Java
have no project file evc reads: their adapter looks at files, and the repository is the project.
Running, caching, comparing before with after, and deciding what blocks is the same for every
language (evc/outcomes.py). For a file with no tests behind it, a contract next to it can stand in
(evc/contracts.py).
"""
from __future__ import annotations

import codecs
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path

NODE_REPORTER = Path(__file__).resolve().parent / "plugin" / "evc_node_reporter.mjs"
WORST = {"failed": 3, "skipped": 2, "passed": 1}


@dataclass(frozen=True)
class Finding:
    """One message of a compiler or type checker, with what the tool itself said around it."""
    file: str
    line: int
    code: str
    message: str
    level: str = "error"      # "warning": the tool does not reject the code for it
    col: int = 0              # 1-based character column where it starts, 0 if the tool gave none
    end_col: int = 0          # exclusive; 0 if unknown or on another line
    notes: tuple = ()         # the tool's own further words (labels, notes, help)
    fixes: tuple = ()         # one edit the tool proposes, as parts: (file, start byte, end byte, replacement)
    unsure: bool = False      # the tool could not read on: a header or dependency it did not find

    def record(self):
        return [self.file, self.line, self.code, self.message, self.level, self.col, self.end_col,
                list(self.notes), [list(f) for f in self.fixes], self.unsure]

    @classmethod
    def of(cls, rec):
        rec = list(rec)
        if len(rec) > 7:
            rec[7] = tuple(rec[7])
            rec[8] = tuple(tuple(f) for f in rec[8])
        return cls(*rec)

    @property
    def key(self):
        """What makes two findings the same one before and after a change. Neither the line of the
        finding nor a line number quoted inside its message: lines move when code above changes."""
        msg = re.sub(r"\b([Ll]ine) \d+\b", r"\1 N", self.message)
        msg = re.sub(r"(\.\w+):\d+(?::\d+)?\b", r"\1:N", msg)
        return (self.file, self.code, msg)


def _rel(path: str, snap: Path) -> str:
    """A path a tool printed, as a path relative to the directory it ran in."""
    p = Path(path)
    if p.is_absolute():
        for base in (snap, snap.resolve()):
            try:
                return str(p.relative_to(base))
            except ValueError:
                pass
        return str(p)
    return os.path.normpath(path)


def _worst(outcomes: dict, test_id: str, outcome: str):
    """Two tests with one name (a loop that declares tests) share an id: the id fails if either does."""
    if WORST[outcome] > WORST.get(outcomes.get(test_id), 0):
        outcomes[test_id] = outcome


class Adapter:
    name = ""
    tool = ""                 # what the compiler leg is called in messages
    marker = None             # the file whose directory is a project of this language
    suffixes: tuple = ()
    dep_dirs: tuple = ()      # git-ignored directories the tools need, linked into snapshots
    blocking_check = True     # False: the project did not ask for this checker; its findings only inform
    inline_tests = False      # tests live in the code files themselves (Rust's #[cfg(test)])
    partial_context = False   # checked file by file without the project's build: an error the file
                              # already had at HEAD says the context is missing, however often it shows
    check_runs_code = False   # the compiler leg itself runs code of the project (build scripts, plugins)

    def available(self) -> bool:
        """Is the toolchain installed?"""
        raise NotImplementedError

    def owns(self, path: str) -> bool:
        """Is this a file of the language (code, tests or project configuration)?"""
        return path.endswith(self.suffixes)

    def is_test(self, path: str) -> bool:
        """On the test side: a test file, or something only tests use."""
        raise NotImplementedError

    def test_named(self, path: str) -> bool:
        """A file the test runner itself would pick up as a test file."""
        raise NotImplementedError

    def syntax(self, root: Path, paths) -> list[Finding]:
        return []

    def prepare(self, snap: Path):
        """Called on a copy before a tool runs in it."""

    def runs_code(self, root: Path) -> bool:
        """Does the compiler leg execute code that belongs to the project?"""
        return self.check_runs_code

    def keep_old_tests(self, snap: Path, base_texts: dict) -> list:
        """For a language whose tests live in the code files: see Rust."""
        return []

    def tests_in_code(self, src: str) -> dict:
        """{test name: its text} for the tests a code file holds (inline_tests only)."""
        return {}

    def check_cmd(self, root: Path, snap: Path, cache: Path, changed=()):
        """One command (a list of words), several (a list of such lists), or None."""
        return None

    def parse_check(self, out: str, snap: Path) -> list[Finding]:
        return []

    def env_key(self, root: Path) -> str:
        """Changes when what a cached run depended on, other than HEAD, changes (installed dependencies)."""
        return ""

    def test_cmd(self, root: Path, snap: Path, outfile: Path, select=None, cover: Path | None = None):
        """(command, extra environment) or None."""
        return None

    def parse_tests(self, out: str, outfile: Path, snap: Path):
        """({test id: passed|failed|skipped}, {scopes whose tests could not be built or loaded})."""
        return {}, set()

    def scope(self, test_id: str) -> str:
        return test_id.split("::")[0]

    def touched(self, test_id: str, test_changes: dict) -> bool:
        """Did the change touch this test or what it stands on? test_changes: {path: (status, HEAD text, text now)}."""
        raise NotImplementedError

    def locate(self, root: Path, test_id: str):
        return None

    def tests_and_asserts(self, src: str):
        """(names of tests declared, number of assertions, number of skips), by pattern."""
        return set(), 0, 0

    def covers(self, root: Path) -> bool:
        """Can the test run say which lines it executed (level 2)?"""
        return False

    def uncovered(self, cover: Path, snap: Path, files: set) -> dict | None:
        """{file: (executed lines, never executed lines)} for `files`; None if there is no coverage data."""
        return None


# --- Go -------------------------------------------------------------------------------------------
class Go(Adapter):
    name, tool, marker, suffixes = "go", "go vet", "go.mod", (".go",)
    _msg = re.compile(r"^(?:vet: )?(\S+?\.go):(\d+)(?::\d+)?: (.+)$")
    _test = re.compile(r"^func\s+(Test\w*)\s*\(", re.M)
    _test_func = re.compile(r"^func\s+(?:Test|Benchmark|Fuzz|Example)\w*\s*\(.*?^\}\n?", re.M | re.S)

    def available(self):
        return shutil.which("go") is not None

    def is_test(self, path):
        return path.endswith("_test.go") or "testdata" in Path(path).parts[:-1]

    def test_named(self, path):
        return path.endswith("_test.go")

    def owns(self, path):
        return path.endswith(".go") or Path(path).name in ("go.mod", "go.sum")

    def syntax(self, root, paths):
        # testdata/ holds files the go tool itself ignores; they may be broken on purpose
        paths = [p for p in paths if p.endswith(".go") and (root / p).is_file() and "testdata" not in Path(p).parts]
        if not paths or not shutil.which("gofmt"):
            return []
        p = subprocess.run(["gofmt", "-l", "-e", *paths], cwd=root, capture_output=True, text=True, timeout=30)
        out, seen = [], set()
        for line in p.stderr.splitlines():
            m = self._msg.match(line)
            if m and m.group(1) not in seen:               # the first error of a file is the one to fix
                seen.add(m.group(1))
                out.append(Finding(_rel(m.group(1), root), int(m.group(2)), "syntax", m.group(3)))
        return out

    def check_cmd(self, root, snap, cache, changed=()):
        return ["go", "vet", "./..."]

    def parse_check(self, out, snap):
        res = []
        for line in out.splitlines():
            m = self._msg.match(line.strip())
            if m:
                res.append(Finding(_rel(m.group(1), snap), int(m.group(2)), "go", m.group(3)))
        return res

    def env_key(self, root):
        try:
            sums = hashlib.sha1((root / "go.sum").read_bytes()).hexdigest()[:10]
        except OSError:
            sums = ""
        return f"{os.environ.get('GOFLAGS', '')}|{sums}"

    def _module(self, snap):
        try:
            m = re.search(r"^module\s+(\S+)", (snap / "go.mod").read_text(errors="replace"), re.M)
        except OSError:
            return ""
        return m.group(1) if m else ""

    def test_cmd(self, root, snap, outfile, select=None, cover=None):
        cmd = ["go", "test", "-json", "-count=1"]
        if cover is not None:
            cmd += [f"-coverprofile={cover}", "-coverpkg=./..."]
        if select:
            names = sorted({t.split("::", 1)[1].split("/")[0] for t in select})
            pkgs = sorted({"./" + self.scope(t) for t in select})
            return cmd + ["-run", "^(" + "|".join(map(re.escape, names)) + ")$", *pkgs], {}
        return cmd + ["./..."], {}

    def parse_tests(self, out, outfile, snap):
        mod = self._module(snap)

        def rel(pkg):
            return (pkg[len(mod):].lstrip("/") or ".") if mod and pkg.startswith(mod) else pkg

        outcomes, failed_pkgs = {}, set()
        word = {"pass": "passed", "fail": "failed", "skip": "skipped"}
        for line in out.splitlines():
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            action, pkg = ev.get("Action"), ev.get("Package")
            if not pkg or action not in word:
                continue
            if ev.get("Test"):
                _worst(outcomes, f"{rel(pkg)}::{ev['Test']}", word[action])
            elif action == "fail":
                failed_pkgs.add(rel(pkg))
        ran = {t.split("::")[0] for t in outcomes}
        return outcomes, {p for p in failed_pkgs if p not in ran}

    def touched(self, test_id, test_changes):
        """A package's test files share one namespace. The change touched a test if it edited that
        test's function, or anything in the package's test files that is not itself a test (helpers,
        TestMain, shared variables), or the package's testdata."""
        pkg, name = test_id.split("::", 1)
        func = re.compile(r"^func\s+" + re.escape(name.split("/")[0]) + r"\s*\(.*?^\}", re.M | re.S)
        for path, (status, base, now) in test_changes.items():
            d = str(Path(path).parent)
            if status == "A":
                continue
            if d.startswith((pkg + "/testdata") if pkg != "." else "testdata"):
                return True
            if d != pkg or not path.endswith("_test.go"):
                continue
            if status == "D" or base is None or now is None:
                return True
            if self._shared(base) != self._shared(now):
                return True                                   # shared code of the package's tests
            was, is_ = func.search(base), func.search(now)
            if was and (not is_ or was.group(0) != is_.group(0)):
                return True
        return False

    def _shared(self, src):
        """A test file without its tests and without comments: what all the package's tests stand on."""
        rest = self._test_func.sub("", src)
        return "\n".join(line.rstrip() for line in rest.splitlines() if line.strip() and not line.strip().startswith("//"))

    def locate(self, root, test_id):
        pkg, name = test_id.split("::", 1)
        pat = re.compile(r"^func\s+" + re.escape(name.split("/")[0]) + r"\s*\(", re.M)
        for f in sorted((root / pkg).glob("*_test.go")):
            text = f.read_text(errors="replace")
            m = pat.search(text)
            if m:
                return str(f.relative_to(root)), text.count("\n", 0, m.start()) + 1
        return None

    def tests_and_asserts(self, src):
        asserts = len(re.findall(r"\bt\.(?:Error|Errorf|Fatal|Fatalf|Fail|FailNow)\(|\b(?:assert|require)\.\w+\(", src))
        return set(self._test.findall(src)), asserts, len(re.findall(r"\bt\.Skip(?:f|Now)?\(", src))

    def covers(self, root):
        return True

    def uncovered(self, cover, snap, files):
        if not cover.is_file():
            return None
        mod = self._module(snap)
        hit, miss = {}, {}
        for line in cover.read_text(errors="replace").splitlines()[1:]:
            m = re.match(r"^(.+):(\d+)\.\d+,(\d+)\.\d+ \d+ (\d+)$", line)
            if not m:
                continue
            f = m.group(1)
            f = f[len(mod):].lstrip("/") if mod and f.startswith(mod) else f
            lines = set(range(int(m.group(2)), int(m.group(3)) + 1))
            (hit if int(m.group(4)) else miss).setdefault(f, set()).update(lines)
        return {f: (hit.get(f, set()), miss.get(f, set()) - hit.get(f, set())) for f in set(hit) | set(miss)}


# --- JavaScript and TypeScript --------------------------------------------------------------------
class JS(Adapter):
    name, tool, marker = "js", "tsc", "package.json"
    suffixes = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
    dep_dirs = ("node_modules",)
    TEST_DIRS = {"test", "tests", "spec", "specs", "__tests__", "__mocks__", "__fixtures__"}
    # what jest, vitest and `node --test` pick up by name
    _test_name = re.compile(r"(?:^|/)(?:[^/]*[._-](?:test|spec)\.[cm]?[jt]sx?|test[._-][^/]*\.[cm]?[jt]sx?|test\.[cm]?[jt]sx?)$")
    _tsc = re.compile(r"^(.+?)\((\d+),\d+\): error (TS\d+): (.+)$")
    _tsc_global = re.compile(r"^error (TS\d+): (.+)$")
    _decl = re.compile(r"""\b(?:test|it)(?:\.only)?\s*\(\s*(['"`])((?:\\.|(?!\1).)+)\1""")
    _VALUE_FLAGS = ("--import", "--require", "-r", "--loader", "--experimental-loader", "--conditions", "-C")
    # with one of these among the dependencies, a .js file may hold syntax node itself cannot parse
    _TRANSPILED = ("react", "preact", "solid-js", "vue", "svelte", "next", "flow-bin", "@babel/core", "babel-jest",
                   "vite", "webpack", "esbuild", "@swc/core", "rollup", "parcel")

    def available(self):
        return shutil.which("node") is not None

    def is_test(self, path):
        parts = {x.lower() for x in Path(path).parts[:-1]}
        return self.test_named(path) or bool(parts & self.TEST_DIRS)

    def test_named(self, path):
        return bool(self._test_name.search(path))

    def owns(self, path):
        return path.endswith(self.suffixes) or Path(path).name in ("package.json", "tsconfig.json")

    def _package(self, root):
        try:
            pkg = json.loads((root / "package.json").read_text())
            return pkg if isinstance(pkg, dict) else {}
        except (OSError, ValueError):
            return {}

    def _deps(self, root):
        pkg = self._package(root)
        return {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}

    def syntax(self, root, paths):
        if any(d in self._deps(root) for d in self._TRANSPILED):
            return []                   # JSX, Flow: what node rejects may be fine for the project's own tools
        out = []
        for p in paths:
            if not p.endswith((".js", ".mjs", ".cjs")) or not (root / p).is_file():
                continue
            r = subprocess.run(["node", "--check", p], cwd=root, capture_output=True, text=True, timeout=30)
            if r.returncode != 0:
                m = re.search(r":(\d+)\n", r.stderr)
                msg = next((x for x in reversed(r.stderr.splitlines()) if "Error" in x), "syntax error")
                out.append(Finding(p, int(m.group(1)) if m else 1, "syntax", msg.strip()))
        return out

    def _bin(self, root, name):
        d = root.resolve()
        for _ in range(5):                                   # a workspace keeps its tools at the top
            local = d / "node_modules" / ".bin" / name
            if local.exists():
                return str(local)
            if d.parent == d:
                break
            d = d.parent
        return shutil.which(name)

    def runner(self, root):
        deps = self._deps(root)
        for r in ("vitest", "jest"):
            if r in deps and self._bin(root, r):
                return r, []
        # `node --import tsx --test test/` in the test script: keep the loaders it needs and the paths it names
        script = str((self._package(root).get("scripts") or {}).get("test", ""))
        try:
            words = shlex.split(script)
        except ValueError:
            words = script.split()
        extra, i = [], (words.index("node") + 1 if "node" in words and "--test" in words else len(words))
        while i < len(words):
            w = words[i]
            if w in ("&&", "||", ";", "|"):
                break
            if w in self._VALUE_FLAGS and i + 1 < len(words):
                extra += [w, words[i + 1]]
                i += 1
            elif w.startswith(("--import=", "--require=", "--loader=", "--experimental-", "--conditions=")):
                extra.append(w)
            elif not w.startswith("-"):
                extra.append(w)
            i += 1
        return "node", extra

    def check_cmd(self, root, snap, cache, changed=()):
        tsc = self._bin(root, "tsc")
        if not (snap / "tsconfig.json").is_file() or not tsc:
            return None
        return [tsc, "--noEmit", "--pretty", "false", "-p", ".", "--incremental", "--tsBuildInfoFile",
                str(cache / "tsbuildinfo")]

    def parse_check(self, out, snap):
        res = []
        for line in out.splitlines():
            m = self._tsc.match(line)
            if m:
                res.append(Finding(_rel(m.group(1), snap), int(m.group(2)), m.group(3), m.group(4)))
                continue
            m = self._tsc_global.match(line)                 # the project as a whole: no input files, a bad option
            if m:
                res.append(Finding("tsconfig.json", 1, m.group(1), m.group(2)))
        return res

    def env_key(self, root):
        marks = []
        for f in ("node_modules/.package-lock.json", "node_modules/.yarn-integrity", "node_modules/.modules.yaml",
                  "node_modules"):
            try:
                st = (root / f).stat()
                marks.append(f"{f}:{st.st_mtime_ns}")
                break
            except OSError:
                pass
        return f"{self.runner(root)[0]}|{'|'.join(marks)}"

    def test_cmd(self, root, snap, outfile, select=None, cover=None):
        runner, extra = self.runner(root)
        files = sorted({self.scope(t) for t in select}) if select else []
        if runner == "vitest":
            return [self._bin(root, "vitest"), "run", "--reporter=json", f"--outputFile={outfile}", *files], {}
        if runner == "jest":
            return [self._bin(root, "jest"), "--json", f"--outputFile={outfile}", *files], {}
        flags = [w for i, w in enumerate(extra) if w.startswith("-") or (i and extra[i - 1] in self._VALUE_FLAGS)]
        paths = []
        for w in (w for w in extra if w not in flags):
            d = snap / w
            if d.is_dir():              # node 20 and earlier took a directory; later versions want files or globs
                paths += sorted(str(f.relative_to(snap)) for f in d.rglob("*")
                                if f.is_file() and f.name.endswith(self.suffixes) and "node_modules" not in f.parts)
            else:
                paths.append(w)
        env = {"NODE_V8_COVERAGE": str(cover)} if cover is not None else {}
        return ["node", *flags, "--test", f"--test-reporter={NODE_REPORTER}",
                f"--test-reporter-destination={outfile}", *(files or paths)], env

    def parse_tests(self, out, outfile, snap):
        outcomes, failed_files = {}, set()
        try:
            text = outfile.read_text(errors="replace")
        except OSError:
            return {}, set()
        if text.lstrip().startswith("{") and '"testResults"' in text:          # jest and vitest
            try:
                data = json.loads(text)
            except ValueError:
                return {}, set()
            word = {"passed": "passed", "failed": "failed"}
            for tr in data.get("testResults", []):
                f = _rel(tr.get("name", ""), snap)
                for a in tr.get("assertionResults", []):
                    _worst(outcomes, f"{f}::{a.get('fullName') or a.get('title')}", word.get(a.get("status"), "skipped"))
                if tr.get("status") == "failed" and not tr.get("assertionResults"):
                    failed_files.add(f)
            return outcomes, failed_files
        stack: dict = {}
        for line in text.splitlines():                                       # node:test, our reporter
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not ev.get("file"):
                continue
            f, name, n = _rel(ev["file"], snap), ev.get("name"), ev.get("nesting", 0)
            if ev["type"] == "test:start":
                stack[f] = stack.get(f, [])[:n] + [name]
            elif ev["type"] in ("test:pass", "test:fail"):
                failed = ev["type"] == "test:fail"
                if name == f or name == ev["file"]:          # the file itself: it did not load
                    if failed:
                        failed_files.add(f)
                elif ev.get("kind") != "suite":
                    full = " > ".join(stack.get(f, [])[:n] + [name])
                    _worst(outcomes, f"{f}::{full}", "skipped" if ev.get("skip") else ("failed" if failed else "passed"))
        ran = {t.split("::")[0] for t in outcomes}
        return outcomes, {f for f in failed_files if f not in ran}

    def touched(self, test_id, test_changes):
        f = self.scope(test_id)
        for path, (status, _, _) in test_changes.items():
            if status == "A":
                continue
            if path == f:
                return True
            # a helper, fixture or mock the tests share: code under a test directory, or its data
            shared = path.endswith(self.suffixes + (".json",)) and not self.test_named(path)
            if shared and self.is_test(path):
                return True
        return False

    def locate(self, root, test_id):
        f, name = test_id.split("::", 1)
        try:
            lines = (root / f).read_text(errors="replace").splitlines()
        except OSError:
            return None
        leaf = name.split(" > ")[-1]
        for i, line in enumerate(lines, 1):
            if leaf in line:
                return f, i
        return f, 1

    def tests_and_asserts(self, src):
        names = {m.group(2) for m in self._decl.finditer(src)}
        asserts = len(re.findall(r"\bexpect\s*\(|\bassert(?:\.\w+)?\s*\(", src))
        skips = len(re.findall(r"\b(?:test|it|describe)\.(?:skip|todo)\s*\(|\bx(?:it|test|describe)\s*\(", src))
        return names, asserts, skips

    def covers(self, root):
        return self.runner(root)[0] == "node"

    def uncovered(self, cover, snap, files):
        """V8's block coverage, one file per test process: character ranges with counts, innermost last."""
        if not cover.is_dir():
            return None
        counts: dict = {}                                   # file -> per-character best count
        for f in cover.glob("*.json"):
            try:
                data = json.loads(f.read_text(errors="replace"))
            except ValueError:
                continue
            for script in data.get("result", []):
                url = script.get("url", "")
                if not url.startswith("file://"):
                    continue
                rel = _rel(url[len("file://"):], snap)
                if rel not in files:
                    continue
                try:
                    size = len((snap / rel).read_text(errors="replace"))
                except OSError:
                    continue
                here = [-1] * size                          # -1: no range says anything about this character
                ranges = [r for fn in script.get("functions", []) for r in fn.get("ranges", [])]
                for r in sorted(ranges, key=lambda r: r["endOffset"] - r["startOffset"], reverse=True):
                    for i in range(max(0, r["startOffset"]), min(size, r["endOffset"])):
                        here[i] = r["count"]
                best = counts.setdefault(rel, [-1] * size)
                if len(best) == size:
                    counts[rel] = [max(a, b) for a, b in zip(best, here)]
        out = {}
        for rel in files - set(counts):                     # never loaded by any test: nothing in it ran
            try:
                text = (snap / rel).read_text(errors="replace")
            except OSError:
                continue
            out[rel] = (set(), {n for n, line in enumerate(text.splitlines(), 1)
                                if line.strip() and not line.strip().startswith(("//", "*", "/*"))})
        for rel, best in counts.items():
            text = (snap / rel).read_text(errors="replace")
            hit, miss, pos = set(), set(), 0
            for n, line in enumerate(text.splitlines(keepends=True), 1):
                marks = [best[pos + i] for i, ch in enumerate(line) if not ch.isspace() and pos + i < len(best)]
                pos += len(line)
                if any(m > 0 for m in marks):
                    hit.add(n)
                elif marks and all(m == 0 for m in marks):
                    miss.add(n)
            out[rel] = (hit, miss)
        return out


# --- Python: the type checker leg -----------------------------------------------------------------
class PyTypes(Adapter):
    """mypy. Where the project configures it, a new type error is the project's own rule and blocks.
    Where mypy is merely installed, the same comparison is made and its findings only inform."""
    name, tool, suffixes = "python-types", "mypy", (".py", ".pyi")
    _msg = re.compile(r"^(.+?\.pyi?):(\d+)(?::\d+)?: error: (.+?)(?:\s+\[([\w-]+)\])?$")

    def _config(self, root):
        for name, pat in (("mypy.ini", None), (".mypy.ini", None), ("pyproject.toml", r"^\[tool\.mypy\]"),
                          ("setup.cfg", r"^\[mypy\]")):
            f = root / name
            if f.is_file():
                text = f.read_text(errors="replace")
                if pat is None or re.search(pat, text, re.M):
                    return text
        return None

    def runs_code(self, root):
        """mypy runs the plugins its configuration names; those can be the project's own."""
        for name in ("mypy.ini", ".mypy.ini", "setup.cfg", "pyproject.toml"):
            try:
                if re.search(r"^\s*plugins\s*=", (root / name).read_text(errors="replace"), re.M):
                    return True
            except OSError:
                pass
        return False

    def available(self):
        return True

    def detect(self, root):
        from .behavior import python_for
        self.blocking_check = self._config(root) is not None
        py = Path(python_for(root))
        # Looking is cheaper than asking: a virtual environment keeps mypy next to its interpreter.
        home = py.parent.parent
        if any(home.glob("lib/python*/site-packages/mypy/__init__.py")) or (home / "Lib/site-packages/mypy").is_dir():
            return True
        if not self.blocking_check:
            return False                # not configured and not in plain sight: do not spend a process on it
        try:
            return subprocess.run([str(py), "-m", "mypy", "--version"], capture_output=True, timeout=30).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def is_test(self, path):
        return False

    def test_named(self, path):
        return False

    def check_cmd(self, root, snap, cache, changed=()):
        from .behavior import python_for
        cmd = [python_for(root), "-m", "mypy", "--no-error-summary", "--no-color-output", "--hide-error-context",
               "--no-pretty", "--show-error-codes", "--cache-dir", str(cache / "mypy")]
        if self.blocking_check:
            cfg = self._config(snap) or ""
            return cmd + ([] if re.search(r"^\s*(files|packages|modules)\s*=", cfg, re.M) else ["."])
        # Not the project's own rule: look at the changed files only, and do not complain about what
        # an unconfigured project cannot have (stubs for its dependencies).
        files = [p for p in changed if p.endswith(".py") and (snap / p).is_file() and self._annotated(snap / p)]
        return cmd + ["--follow-imports=silent", "--ignore-missing-imports", *files] if files else None

    @staticmethod
    def _annotated(path: Path) -> bool:
        """mypy skips the bodies of functions without annotations: such a file is not worth a run."""
        import ast
        try:
            tree = ast.parse(path.read_text(errors="replace"))
        except (OSError, SyntaxError, ValueError):
            return False
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                a = node.args
                if node.returns is not None or any(x.annotation is not None for x in a.args + a.kwonlyargs + a.posonlyargs):
                    return True
        return False

    def parse_check(self, out, snap):
        res = []
        for line in out.splitlines():
            m = self._msg.match(line)
            if m:
                res.append(Finding(_rel(m.group(1), snap), int(m.group(2)), m.group(4) or "mypy", m.group(3)))
        return res


def _byte_col_to_char(line_bytes: bytes, col: int) -> int:
    """A 1-based byte column as a 1-based character column."""
    return len(line_bytes[:max(0, col - 1)].decode("utf-8", "replace")) + 1


_RUST_SKIP = re.compile(r"//[^\n]*|/\*.*?\*/|r(#*)\".*?\"\1|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])'", re.S)


def _block_end(src: str, start: int) -> int:
    """The index just past the brace block that opens at or after `start`, reading past braces in
    comments, strings and character literals. -1 if it does not close."""
    i = src.find("{", start)
    depth = 0
    while 0 <= i < len(src):
        m = _RUST_SKIP.match(src, i)
        if m:
            i = m.end()
            continue
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return -1


def _test_modules(src: str) -> list:
    """[(start, end)] of every `#[cfg(test)] mod name { ... }` in a Rust file."""
    out = []
    gap = r"(?:\s|//[^\n]*\n|/\*.*?\*/|#\[[^\]]*\])*"          # comments and other attributes in between
    for m in re.finditer(r"#\[cfg\(test\)\]" + gap + r"(?:pub(?:\([^)]*\))?\s+)?mod\s+\w+\s*\{", src, re.S):
        end = _block_end(src, m.end() - 1)
        if end > 0 and not (out and m.start() < out[-1][1]):
            out.append((m.start(), end))
    return out


def _fn_text(src: str, name: str, opener: str = "fn"):
    """The text of the function `name`, by matching braces. None if it is not there."""
    m = re.search(r"\b" + opener + r"\s+" + re.escape(name) + r"\s*(?:<[^>{]*>)?\s*\(", src)
    if not m:
        return None
    start = src.find("{", m.end())
    if start < 0:
        return None
    depth = 0
    for i in range(start, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[m.start():i + 1]
    return None


class Rust(Adapter):
    """A Cargo project. cargo check for the compiler leg, cargo test for the tests.

    Unit tests live inside the code files (#[cfg(test)]), so a changed code file brings its changed
    tests along; a failing test whose own text the change edited is then a question, not a block.
    Files under tests/ are test files like in any other language. Doc tests are not run: their names
    carry line numbers, which move."""
    name, tool, marker, suffixes = "rust", "cargo check", "Cargo.toml", (".rs",)
    inline_tests = True
    check_runs_code = True          # build.rs and procedural macros run inside cargo check
    _running = re.compile(r"^\s*Running (?:unittests )?(\S+) \((.+)\)\s*$")
    _result = re.compile(r"^test (.+?) \.\.\. (ok|FAILED|ignored|failed)\b")
    _test = re.compile(r"#\[(?:\w+::)?test\]\s*(?:#\[[^\]]*\]\s*)*(?:pub\s+)?(?:async\s+)?fn\s+(\w+)")

    def available(self):
        return shutil.which("cargo") is not None

    def owns(self, path):
        return path.endswith(".rs") or Path(path).name in ("Cargo.toml", "Cargo.lock")

    def is_test(self, path):
        return Path(path).parts[:1] in (("tests",), ("benches",))

    def test_named(self, path):
        parts = Path(path).parts
        return len(parts) == 2 and parts[0] == "tests" and path.endswith(".rs")

    def prepare(self, snap):
        """cargo decides what to rebuild by file times, and the two copies share one build
        directory: a copy whose files are older than the last build would be taken for built.
        Make every source newer than any build so far; dependencies stay built."""
        now = None
        for f in snap.rglob("*"):
            if f.suffix in (".rs", ".toml") and f.is_file() and "target" not in f.parts:
                os.utime(f, now)

    def tests_in_code(self, src):
        out = {}
        for m in re.finditer(r"#\[(?:\w+::)?test\b[^\]]*\]", src):
            fn = re.compile(r"\s*(?:#\[[^\]]*\]\s*)*(?:pub\s+)?(?:async\s+)?fn\s+(\w+)").match(src, m.end())
            if fn:
                end = _block_end(src, fn.end())
                out[fn.group(1)] = " ".join(src[m.start():end if end > 0 else fn.end()].split())
        return out

    @staticmethod
    def _workspace_prefix(snap: Path) -> str:
        """Where this crate sits inside its workspace ("" if it is the root): cargo prints paths
        relative to the workspace root, not to the member it was run in."""
        for i, up in enumerate(list(snap.parents)[:6]):
            try:
                if re.search(r"^\s*\[workspace\]", (up / "Cargo.toml").read_text(errors="replace"), re.M):
                    return snap.relative_to(up).as_posix() + "/"
            except OSError:
                continue
        return ""

    def keep_old_tests(self, snap: Path, base_texts: dict) -> list:
        """Put HEAD's unit tests back into the changed code files of a copy, so that the tests that
        run are the ones from before the change. Done where a file has one test module before and
        after; returns the files it was done in."""
        done = []
        for rel, base in base_texts.items():
            f = snap / rel
            try:
                now = f.read_text(errors="replace")
            except OSError:
                continue
            was, is_ = _test_modules(base or ""), _test_modules(now)
            if len(was) == 1 and len(is_) == 1 and base[was[0][0]:was[0][1]] != now[is_[0][0]:is_[0][1]]:
                f.write_text(now[:is_[0][0]] + base[was[0][0]:was[0][1]] + now[is_[0][1]:])
                done.append(rel)
        return done

    @staticmethod
    def _target(cdir: Path) -> str:
        """One build directory for both sides and for every HEAD (cdir is .evc/cache/<HEAD>):
        dependencies compile once."""
        return str(Path(cdir).parent / "cargo-target")

    def check_cmd(self, root, snap, cache, changed=()):
        return ["cargo", "check", "--message-format=json", "--all-targets", "--target-dir", self._target(Path(cache).parents[1])]

    def parse_check(self, out, snap):
        res, seen = [], set()
        prefix = self._workspace_prefix(snap)

        def rel(name):
            return _rel(name[len(prefix):] if prefix and name.startswith(prefix) else name, snap)
        for line in out.splitlines():
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            m = ev.get("message") if ev.get("reason") == "compiler-message" else None
            if not m or m.get("level") not in ("error", "warning"):
                continue
            spans = m.get("spans") or []
            prim = next((sp for sp in spans if sp.get("is_primary")), None)
            if prim is None:
                continue                                    # "aborting due to..." and the like
            # paths are relative to the workspace root, which is where cargo ran
            file = rel(prim["file_name"])
            if file.startswith(("/", "..")):
                continue                                    # inside a dependency or the standard library
            notes = [f"{sp['line_start']}행: {sp['label']}" for sp in spans if sp.get("label")]
            fixes = ()
            for child in m.get("children") or []:
                if child.get("message"):
                    notes.append(f"{child.get('level', 'note')}: {child['message']}")
                parts = [sp for sp in child.get("spans") or [] if sp.get("suggested_replacement") is not None]
                if parts and not fixes and all(sp.get("suggestion_applicability") == "MachineApplicable" and
                                               not rel(sp["file_name"]).startswith(("/", ".."))
                                               for sp in parts):
                    fixes = tuple((rel(sp["file_name"]), sp["byte_start"], sp["byte_end"],
                                   sp["suggested_replacement"]) for sp in parts)
            code = (m.get("code") or {}).get("code") or m["level"]
            same_line = prim.get("line_end") == prim.get("line_start")
            f = Finding(file, prim["line_start"], code, m["message"], m["level"], prim.get("column_start", 0),
                        prim.get("column_end", 0) if same_line else 0, tuple(notes), fixes)
            ident = (f.file, f.line, f.col, f.code, f.message)
            if ident not in seen:                           # cargo says it once per target (lib, lib test)
                seen.add(ident)
                res.append(f)
        return res

    def env_key(self, root):
        d, lock = root, b""
        for d in [root, *root.parents][:6]:                 # a workspace keeps its lock file above the member
            try:
                lock = (d / "Cargo.lock").read_bytes()
                break
            except OSError:
                continue
        return f"{os.environ.get('RUSTFLAGS', '')}|{hashlib.sha1(lock).hexdigest()[:10]}"

    def test_cmd(self, root, snap, outfile, select=None, cover=None):
        cmd = ["cargo", "test", "--no-fail-fast", "--tests", "--target-dir", self._target(outfile.parent)]
        if select:
            cmd += ["--", "--exact", *sorted({t.split("::", 1)[1] for t in select})]
        return cmd, {"RUST_BACKTRACE": "0"}

    def parse_tests(self, out, outfile, snap):
        outcomes, scope = {}, None
        word = {"ok": "passed", "FAILED": "failed", "failed": "failed", "ignored": "skipped"}
        for line in out.splitlines():
            m = self._running.match(line)
            if m:
                crate = re.sub(r"-[0-9a-f]{8,}$", "", Path(m.group(2)).name)
                scope = f"{crate}@{m.group(1)}"
                continue
            m = self._result.match(line)
            if m and scope:
                _worst(outcomes, f"{scope}::{m.group(1).split(' - ')[0]}", word[m.group(2)])
        # A target that did not compile ran no test: its tests have no outcome, and the caller
        # treats a run without any outcome as one that did not start.
        return outcomes, set()

    def _files(self, root, scope):
        rel = scope.split("@", 1)[-1]
        if (root / rel).is_file():
            return [rel]
        return [str(f.relative_to(root)) for f in sorted(root.glob("*/" + rel))][:3]

    def touched(self, test_id, test_changes):
        """The change touched a test if it edited the test function's own text, or (for a file
        under tests/) anything else in that file."""
        scope, name = test_id.split("::", 1)
        fn = name.split("::")[-1]
        target = scope.split("@", 1)[-1]
        for path, (status, base, now) in test_changes.items():
            if status == "A" or not path.endswith(".rs"):
                continue
            if self.is_test(path):
                if path.endswith(target) or len(Path(path).parts) > 2:     # the test file, or a module it shares
                    return True
                continue
            if base is None or now is None:
                if base is not None and _fn_text(base, fn) is not None:
                    return True
                continue
            was = _fn_text(base, fn)
            if was is not None and "#[test]" in base and was != _fn_text(now, fn):
                # only if that function is a test in this file (the name may also be a plain function)
                if re.search(r"#\[(?:\w+::)?test\][^{;]*\bfn\s+" + re.escape(fn) + r"\b", base):
                    return True
        return False

    def locate(self, root, test_id):
        scope, name = test_id.split("::", 1)
        fn = name.split("::")[-1]
        pat = re.compile(r"\bfn\s+" + re.escape(fn) + r"\s*\(")
        first = self._files(root, scope)
        rest = [] if "::" not in name else [str(f.relative_to(root)) for f in sorted(root.rglob("*.rs"))
                                            if "target" not in f.parts][:200]
        for rel in first + rest:
            try:
                text = (root / rel).read_text(errors="replace")
            except OSError:
                continue
            m = pat.search(text)
            if m:
                return rel, text.count("\n", 0, m.start()) + 1
        return None

    def tests_and_asserts(self, src):
        return (set(self._test.findall(src)), len(re.findall(r"\b(?:debug_)?assert(?:_eq|_ne)?!", src)),
                len(re.findall(r"#\[ignore\b", src)))


class CFamily(Adapter):
    """C and C++, one translation unit at a time: gcc/g++ -fsyntax-only, never a build.

    The flags of a translation unit come from compile_commands.json if the project has one (CMake
    and Bear write it); otherwise the file's own directory, the project root and include/ are the
    include path. A file the compiler could not read to the end, because a header was not found,
    has no result: that is said, and nothing in that file is reported as an error."""
    name, tool, marker = "c", "gcc", None
    partial_context = True
    suffixes = (".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx")
    DATABASES = ("compile_commands.json", "build/compile_commands.json")
    # What a compilation database may contribute: where headers are, what is defined, the dialect.
    # Nothing that names a program to run (-wrapper, -fplugin, -B, -specs) or changes what the
    # compiler does with the file (-E, -o).
    _VALUED = ("-I", "-isystem", "-iquote", "-idirafter", "-D", "-U", "-include", "-x")
    _PLAIN = re.compile(r"^-(?:std=|O|g|m|pthread$|pedantic|ansi$|f(?!plugin|diagnostics|syntax-only)|W(?![pal],))")
    UNITS = (".c", ".cc", ".cpp", ".cxx")
    MAX_UNITS = 20
    _msg = re.compile(r"^(.+?):(\d+):(?:(\d+):)?\s*(fatal error|error|warning|note):\s*(.+)$")
    _fixit = re.compile(r'^fix-it:"([^"\\]+)":\{(\d+):(\d+)-(\d+):(\d+)\}:"((?:[^"\\]|\\.)*)"$')
    _missing = re.compile(r"No such file or directory|file not found")
    _extra: dict = {}

    def available(self):
        return shutil.which("gcc") is not None or shutil.which("g++") is not None

    def owns(self, path):
        return path.endswith(self.suffixes)

    def is_test(self, path):
        return False

    def test_named(self, path):
        return False

    @classmethod
    def _tool(cls, path: str) -> str:
        return "gcc" if path.endswith(".c") else "g++"

    @classmethod
    def _flags(cls, tool: str) -> list:
        """The diagnostics flags this compiler understands (clang under the name gcc knows fewer)."""
        if tool not in cls._extra:
            want = ["-fdiagnostics-column-unit=byte", "-fdiagnostics-parseable-fixits"]
            ok = []
            for flag in want:
                try:
                    r = subprocess.run([tool, flag, "-fsyntax-only", "-x", "c", os.devnull],
                                       capture_output=True, timeout=10)
                    if r.returncode == 0:
                        ok.append(flag)
                except (OSError, subprocess.SubprocessError):
                    pass
            cls._extra[tool] = ok
        return cls._extra[tool]

    def _units(self, snap: Path, changed) -> list:
        """The translation units to compile: the changed ones, and those that include a changed header."""
        units = [c for c in changed if c.endswith(self.UNITS) and (snap / c).is_file()]
        headers = {Path(c).name for c in changed if c.endswith(self.suffixes) and not c.endswith(self.UNITS)}
        if headers:
            inc = re.compile(r'#\s*include\s*["<](?:[^">]*/)?(' + "|".join(map(re.escape, sorted(headers))) + r')[">]')
            seen = 0
            for f in sorted(snap.rglob("*")):
                if seen > 4000 or len(units) >= self.MAX_UNITS:
                    break
                if f.suffix not in self.UNITS or not f.is_file() or ".git" in f.parts:
                    continue
                seen += 1
                rel = f.relative_to(snap).as_posix()
                try:
                    if rel not in units and inc.search(f.read_text(errors="replace")):
                        units.append(rel)
                except OSError:
                    pass
        return units[:self.MAX_UNITS]

    @classmethod
    def _database(cls, root: Path) -> dict:
        """{source path relative to the project: (directory, arguments)} from compile_commands.json."""
        for cand in cls.DATABASES:
            try:
                data = json.loads((root / cand).read_text())
            except (OSError, ValueError, RecursionError):
                continue
            out = {}
            for e in data if isinstance(data, list) else []:
                try:
                    d = Path(e["directory"])
                    f = (d / e["file"]).resolve()
                    args = e.get("arguments") or shlex.split(e["command"])
                    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
                        continue
                    out[f.relative_to(root.resolve()).as_posix()] = (d, args)
                except (KeyError, ValueError, TypeError, AttributeError):
                    continue
            return out
        return {}

    @classmethod
    def _flags_from(cls, args: list) -> list:
        keep, i = [], 1
        while i < len(args):
            a = args[i]
            if a in cls._VALUED and i + 1 < len(args):
                keep += [a, args[i + 1]]
                i += 2
                continue
            if any(a.startswith(v) and len(a) > len(v) for v in cls._VALUED) or cls._PLAIN.match(a):
                keep.append(a)
            i += 1
        return keep

    def check_cmd(self, root, snap, cache, changed=()):
        units = self._units(snap, changed)
        if not units:
            return None
        # A database the change itself brings or edits would let the change choose how it is
        # compiled. It is used only as it is outside the change (a generated, git-ignored file).
        db = {} if any(c in self.DATABASES for c in changed) else self._database(root)
        cmds = []
        real = str(root.resolve())
        for u in units:
            tool = self._tool(u)
            if shutil.which(tool) is None:
                continue
            flags = ["-fsyntax-only", "-fdiagnostics-color=never", "-fmessage-length=0", *self._flags(tool)]
            if u in db:
                d, args = db[u]
                # paths into the working tree become paths into the copy
                keep = [a.replace(real if real in a else str(root), str(snap), 1) for a in self._flags_from(args)]
                where = Path(str(d.resolve()).replace(real, str(snap), 1))
                if snap in where.parents or where == snap:
                    where.mkdir(parents=True, exist_ok=True)
                else:
                    where = snap                            # a build directory outside the repository: not ours to make
                cmds.append(["env", "-C", str(where), tool, *keep, *flags, str(snap / u)])
            else:
                inc = ["-I.", f"-I{Path(u).parent.as_posix()}"] + (["-Iinclude"] if (snap / "include").is_dir() else [])
                cmds.append([tool, "-Wall", "-Wextra", *inc, *flags, u])
        return cmds or None

    def env_key(self, root):
        try:
            db = hashlib.sha1((root / "compile_commands.json").read_bytes()).hexdigest()[:10]
        except OSError:
            db = ""
        return f"{os.environ.get('CPATH', '')}|{db}"

    def parse_check(self, out, snap):
        res, lines_of = [], {}

        def content(rel):
            if rel not in lines_of:
                try:
                    lines_of[rel] = (snap / rel).read_bytes().splitlines(keepends=True)
                except OSError:
                    lines_of[rel] = []
            return lines_of[rel]

        byte_cols = "-fdiagnostics-column-unit=byte" in self._flags("gcc" if shutil.which("gcc") else "g++")
        for line in out.splitlines():
            fx = self._fixit.match(line)
            if fx and res:
                rel = _rel(fx.group(1), snap)
                body = content(rel)
                l1, c1, l2, c2 = (int(fx.group(i)) for i in (2, 3, 4, 5))
                if 0 < l1 <= len(body) and 0 < l2 <= len(body):
                    start = sum(len(x) for x in body[:l1 - 1]) + c1 - 1
                    end = sum(len(x) for x in body[:l2 - 1]) + c2 - 1
                    # the replacement is a C string literal: octal escapes are bytes of UTF-8
                    repl = codecs.escape_decode(fx.group(6).encode())[0].decode("utf-8", "replace")
                    last = res[-1]
                    if not last.fixes and last.line == l1 and last.file == rel:
                        res[-1] = replace(last, fixes=((rel, start, end, repl),))
                continue
            m = self._msg.match(line)
            if not m:
                continue
            rel, n, col, level, text = _rel(m.group(1), snap), int(m.group(2)), int(m.group(3) or 0), m.group(4), m.group(5)
            if level == "note":
                if res:
                    last = res[-1]
                    res[-1] = replace(last, notes=(*last.notes, f"{n}행: {text}"))
                continue
            if rel.startswith(("/", "..")):
                continue                                    # a system header
            body = content(rel)
            if col and byte_cols and 0 < n <= len(body):
                col = _byte_col_to_char(body[n - 1], col)
            flag = re.search(r"\s*\[(-W[^\]]+)\]$", text)
            if flag:
                text = text[:flag.start()]
            unsure = level == "fatal error" and bool(self._missing.search(text))
            res.append(Finding(rel, n, flag.group(1) if flag else "error", text,
                               "warning" if level == "warning" else "error", col, 0, (), (), unsure))
        return res


class Java(Adapter):
    """Java, by javac alone: the changed files, the files next to them, and the files that name a
    changed class, with the source roots on the source path (found from the package declarations,
    plus the usual src/*/java directories). No build tool is run, so a library the project gets
    from Maven or Gradle is not there; what javac could not resolve for that reason is not a
    finding, and the file is said to have no full result."""
    name, tool, marker, suffixes = "java", "javac", None, (".java",)
    partial_context = True
    MAX_FILES = 40
    _msg = re.compile(r"^(.+?\.java):(\d+): (error|warning): (.+)$")
    _missing = re.compile(r"^package \S+ does not exist$|^cannot access \S+$")
    _pkg = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.M)

    def available(self):
        return shutil.which("javac") is not None

    def is_test(self, path):
        return False

    def test_named(self, path):
        return False

    def _root_of(self, snap: Path, rel: str) -> str:
        """The source root of a file: its directory with the package's directories taken off."""
        try:
            m = self._pkg.search((snap / rel).read_text(errors="replace"))
        except OSError:
            m = None
        d = Path(rel).parent
        if m:
            parts = m.group(1).split(".")
            if d.parts[-len(parts):] == tuple(parts):
                d = Path(*d.parts[:-len(parts)]) if len(d.parts) > len(parts) else Path(".")
        return d.as_posix()

    def check_cmd(self, root, snap, cache, changed=()):
        java = [c for c in changed if c.endswith(".java")]
        files = [c for c in java if (snap / c).is_file()]
        # the directories the change is in: a deleted file's too, whose users are still there
        dirs = sorted({Path(c).parent.as_posix() for c in java})
        if not dirs:
            return None
        # Classes of one package find each other when they are compiled together, whatever the
        # directory is called: take the files next to the changed ones.
        for d in dirs:
            for f in sorted((snap / d).glob("*.java")):
                rel = f.relative_to(snap).as_posix()
                if rel not in files and len(files) < self.MAX_FILES:
                    files.append(rel)
        if not files:
            return None
        roots = {self._root_of(snap, f) for f in files}
        roots |= {d.relative_to(snap).as_posix() for d in snap.glob("**/src/*/java") if d.is_dir() and ".git" not in d.parts}
        names = {Path(c).stem for c in java}
        word = re.compile(r"\b(" + "|".join(map(re.escape, sorted(names))) + r")\b")
        for r in sorted(roots):                             # who else names a changed class
            for f in sorted((snap / r).rglob("*.java")):
                if len(files) >= self.MAX_FILES:
                    break
                rel = f.relative_to(snap).as_posix()
                try:
                    if rel not in files and word.search(f.read_text(errors="replace")):
                        files.append(rel)
                except OSError:
                    pass
        out = Path(cache) / "classes"
        return ["javac", "-proc:none", "-Xlint:all", "-encoding", "UTF-8", "-implicit:none", "-d", str(out),
                "-sourcepath", os.pathsep.join(sorted(roots)), *files]

    def parse_check(self, out, snap):
        res = []
        lines = out.splitlines()
        for i, line in enumerate(lines):
            m = self._msg.match(line)
            if not m:
                continue
            rel, n, level, text = _rel(m.group(1), snap), int(m.group(2)), m.group(3), m.group(4)
            col, notes = 0, []
            for later in lines[i + 1:i + 8]:
                if self._msg.match(later):
                    break
                if re.match(r"^\s*\^\s*$", later):
                    col = later.index("^") + 1
                elif re.match(r"^\s+(symbol|location|required|found|reason):", later):
                    notes.append(" ".join(later.split()))
            symbol = next((x for x in notes if x.startswith("symbol:")), "")
            if text == "cannot find symbol" and symbol:
                text += f" ({symbol[len('symbol:'):].strip()})"       # which one: two of these are not one finding
            lint = re.match(r"^\[(\w[\w-]*)\] ", text)
            res.append(Finding(rel, n, lint.group(1) if lint else "error", text, level, col, 0, tuple(notes), (),
                               bool(self._missing.match(text))))
        # In a file that is missing a library, a name javac cannot find is most likely from that
        # library. Its other errors (a wrong type, a missing return) do not depend on it and stand.
        lost = {f.file for f in res if f.unsure}
        return [replace(f, unsure=f.unsure or (f.file in lost and f.message.startswith("cannot find symbol")))
                for f in res]


ADAPTERS = [Go(), JS(), Rust(), CFamily(), Java()]
CHECK_ONLY = [PyTypes()]
