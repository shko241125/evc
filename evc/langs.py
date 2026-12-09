"""Language adapters: what evc needs to know about a language to check a change in it.

Three levels of evidence, each needing more from the language:

  level 1  the language's own compiler or type checker, run before and after the change (only
           what the change introduced is reported), and the pre-change tests, run before and after
  level 2  + which changed lines the pre-change tests executed
  level 3  + every call of a changed function compared, input by input (evc/behavior.py)

  Python      level 3 (engine.py, behavior.py); the type checker leg here, if mypy is at hand
  Go          level 2
  JavaScript  level 2 with `node --test`, level 1 with vitest or jest (TypeScript included)

An adapter only builds commands and reads their output, for one project directory (the directory
that holds go.mod or package.json; a repository may hold several). Running, caching, comparing
before with after, and deciding what blocks is the same for every language (evc/outcomes.py).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

NODE_REPORTER = Path(__file__).resolve().parent / "plugin" / "evc_node_reporter.mjs"
WORST = {"failed": 3, "skipped": 2, "passed": 1}


@dataclass(frozen=True)
class Finding:
    """One message of a compiler or type checker."""
    file: str
    line: int
    code: str
    message: str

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

    def check_cmd(self, root: Path, snap: Path, cache: Path, changed=()):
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


ADAPTERS = [Go(), JS()]
CHECK_ONLY = [PyTypes()]
