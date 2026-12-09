"""Does evc lose anything the language's own compiler says, what does it add, and what does it cost?

For each language, one small project and three changes to it (the design is that of
InlineContracts' scripts/compare.cjs, run here through evc instead of a wrapper):

  clean          an edit that changes nothing: the compiler accepts it, evc must report nothing
  native-error   an error the compiler rejects: evc must block with a compile finding at that line
  wrong          `< 10` becomes `<= 10`: the compiler accepts it; evc must still block, from
                 evidence that predates the change (a pre-change test, or a contract at HEAD)

And the time: the compiler called directly on the working tree, against a whole `evc check` of
the same change with HEAD's side already cached (the state an editor or an agent is in after its
first check). Both are run alternately and the medians reported.

    python bench/languages.py [runs]        writes results/languages.json and results/languages.md
"""
from __future__ import annotations

import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evc import engine  # noqa: E402

CONTRACT = json.dumps({"anchor": "n <", "description": "0 이상 10 미만", "cases": [
    {"input": "-1", "expected": False}, {"input": "0", "expected": True}, {"input": "9", "expected": True},
    {"input": "10", "expected": False}]})

C_SRC = ('#include <stdio.h>\n#include <stdlib.h>\n\nint main(int argc, char **argv) {\n    if (argc != 2) return 2;\n'
         '    int n = atoi(argv[1]);\n    puts(n >= 0 && n < 10 ? "true" : "false");\n    return 0;\n}\n')
CPP_SRC = ('#include <iostream>\n#include <string>\n\nint main(int argc, char **argv) {\n    if (argc != 2) return 2;\n'
           '    int n = std::stoi(argv[1]);\n    std::cout << (n >= 0 && n < 10 ? "true" : "false") << "\\n";\n    return 0;\n}\n')
JAVA_SRC = ('public class Range {\n    public static void main(String[] args) {\n        int n = Integer.parseInt(args[0]);\n'
            '        System.out.println(n >= 0 && n < 10);\n    }\n}\n')
RS_LIB = ('pub fn in_range(n: i64) -> bool {\n    n >= 0 && n < 10\n}\n\n#[cfg(test)]\nmod tests {\n    use super::*;\n\n'
          '    #[test]\n    fn upper() {\n        assert!(!in_range(10));\n        assert!(in_range(9));\n    }\n}\n')
GO_SRC = 'package rng\n\nfunc InRange(n int) bool {\n\treturn n >= 0 && n < 10\n}\n'
GO_TEST = ('package rng\n\nimport "testing"\n\nfunc TestUpper(t *testing.T) {\n\tif InRange(10) || !InRange(9) {\n'
           '\t\tt.Fatal("range")\n\t}\n}\n')
TS_SRC = 'export function inRange(n: number): boolean {\n  return n >= 0 && n < 10;\n}\n'
TS_TEST = ('import { test } from "node:test";\nimport assert from "node:assert/strict";\nimport { inRange } from "../src/range.ts";\n\n'
           'test("upper", () => {\n  assert.equal(inRange(10), false);\n  assert.equal(inRange(9), true);\n});\n')

LANGS = [
    dict(name="c", needs=["gcc"], file="range.c", evidence="계약",
         files={"range.c": C_SRC, "range.c.contract.json": CONTRACT},
         clean=("return 0;\n}", "return 0; /* same */\n}"), bad=("int n = atoi(argv[1]);", "int n = atoi(argv[1]) + missing;"), bad_line=6,
         direct=["gcc", "-fsyntax-only", "-Wall", "-Wextra", "range.c"]),
    dict(name="c++", needs=["g++"], file="range.cpp", evidence="계약",
         files={"range.cpp": CPP_SRC, "range.cpp.contract.json": CONTRACT},
         clean=("return 0;\n}", "return 0; // same\n}"), bad=("int n = std::stoi(argv[1]);", 'int n = "text";'), bad_line=6,
         direct=["g++", "-fsyntax-only", "-Wall", "-Wextra", "range.cpp"]),
    dict(name="java", needs=["javac", "java"], file="Range.java", evidence="계약",
         files={"Range.java": JAVA_SRC, "Range.java.contract.json": CONTRACT},
         clean=("    }\n}\n", "    } // same\n}\n"), bad=("int n = Integer.parseInt(args[0]);", 'int n = "text";'), bad_line=3,
         direct=["javac", "-proc:none", "-d", "{tmp}", "Range.java"]),
    dict(name="rust", needs=["cargo"], file="src/lib.rs", evidence="변경 전 테스트",
         files={"Cargo.toml": '[package]\nname = "rng"\nversion = "0.1.0"\nedition = "2021"\n', "src/lib.rs": RS_LIB,
                ".gitignore": "target/\nCargo.lock\n"},
         clean=("    n >= 0 && n < 10\n", "    n >= 0 && n < 10 // same\n"),
         bad=("    n >= 0 && n < 10\n", "    let s = String::new();\n    let t = s;\n    n >= 0 && n < 10 && s.len() == t.len()\n"), bad_line=4,
         direct=["cargo", "check", "--quiet", "--all-targets"]),
    dict(name="go", needs=["go"], file="rng/range.go", evidence="변경 전 테스트",
         files={"go.mod": "module example.com/rng\n\ngo 1.21\n", "rng/range.go": GO_SRC, "rng/range_test.go": GO_TEST},
         clean=("\treturn n >= 0 && n < 10\n", "\treturn n >= 0 && n < 10 // same\n"),
         bad=("\treturn n >= 0 && n < 10\n", '\treturn n >= 0 && n < "ten"\n'), bad_line=4,
         direct=["go", "vet", "./..."]),
    dict(name="typescript", needs=["tsc", "node"], file="src/range.ts", evidence="변경 전 테스트",
         files={"package.json": '{"name": "rng", "type": "module", "scripts": {"test": "node --test"}}\n',
                "tsconfig.json": '{"compilerOptions": {"strict": true, "noEmit": true, "target": "ES2022", "module": "NodeNext", '
                                 '"allowImportingTsExtensions": true, "skipLibCheck": true, "types": []}, "include": ["src"]}\n',
                "src/range.ts": TS_SRC, "test/range.test.ts": TS_TEST},
         clean=("  return n >= 0 && n < 10;\n", "  return n >= 0 && n < 10; // same\n"),
         bad=("  return n >= 0 && n < 10;\n", '  return "text";\n'), bad_line=2,
         direct=["tsc", "--noEmit", "-p", "."]),
]


def sh(d, *cmd, env=None):
    return subprocess.run(cmd, cwd=d, capture_output=True, text=True, env={**os.environ, "JAVA_TOOL_OPTIONS": "", **(env or {})})


def repo(lang, base: Path) -> Path:
    d = base / lang["name"].replace("+", "p")
    d.mkdir(parents=True)
    for rel, text in lang["files"].items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(text)
    sh(d, "git", "init", "-q", "-b", "main")
    sh(d, "git", "-c", "user.name=b", "-c", "user.email=b@example.invalid", "add", "-A")
    sh(d, "git", "-c", "user.name=b", "-c", "user.email=b@example.invalid", "commit", "-q", "-m", "base")
    return d


def direct(lang, d: Path, tmp: Path):
    cmd = [str(tmp) if w == "{tmp}" else w for w in lang["direct"]]
    t0 = time.perf_counter()
    r = sh(d, *cmd, env={"CARGO_TARGET_DIR": str(tmp / "target"), "GOFLAGS": "-mod=mod"})
    return r.returncode, time.perf_counter() - t0


def evc(d: Path):
    t0 = time.perf_counter()
    r = engine.check(d)
    return r, time.perf_counter() - t0


def measure(lang, base: Path, runs: int) -> dict:
    if any(shutil.which(t) is None for t in lang["needs"]):
        return dict(name=lang["name"], available=False, missing=[t for t in lang["needs"] if shutil.which(t) is None])
    d, tmp = repo(lang, base), base / (lang["name"].replace("+", "p") + "-tmp")
    tmp.mkdir()
    src, target = lang["files"][lang["file"]], d / lang["file"]
    row = dict(name=lang["name"], available=True, evidence=lang["evidence"], cases={})
    changes = dict(clean=lang["clean"], native_error=lang["bad"], wrong=("< 10", "<= 10"))
    for label, (old, new) in changes.items():
        assert old in src, (lang["name"], label)
        target.write_text(src.replace(old, new, 1))
        rc, _ = direct(lang, d, tmp)
        evc(d)                                      # the first check at this HEAD pays for HEAD's side
        dt, et, r = [], [], None
        for i in range(runs):
            order = (direct, evc) if i % 2 == 0 else (evc, direct)
            for f in order:
                if f is direct:
                    rc, s = direct(lang, d, tmp)
                    dt.append(s)
                else:
                    r, s = evc(d)
                    et.append(s)
        diags = r["_diags"]
        blocks = [x for x in diags if x.gate == "block"]
        compile_at = [x.line for x in diags if x.kind == "compile" and x.file == lang["file"]]
        if label == "clean":
            ok = rc == 0 and not [x for x in diags if x.kind != "note"]
        elif label == "native_error":
            ok = rc != 0 and lang["bad_line"] in compile_at
        else:
            ok = rc == 0 and any(x.kind == "regress" for x in blocks)
        row["cases"][label] = dict(direct_exit=rc, evc=sorted({x.kind for x in diags if x.kind != "note"}),
                                   blocked=bool(blocks), as_expected=ok,
                                   direct_ms=round(statistics.median(dt) * 1000, 1), evc_ms=round(statistics.median(et) * 1000, 1))
        target.write_text(src)
    return row


def main():
    runs = int(sys.argv[1]) if len(sys.argv) > 1 else 7
    base = Path(tempfile.mkdtemp(prefix="evc-languages-"))
    os.environ.setdefault("GOFLAGS", "-mod=mod")
    try:
        rows = [measure(lang, base, runs) for lang in LANGS]
    finally:
        shutil.rmtree(base, ignore_errors=True)
    out = ROOT / "results"
    (out / "languages.json").write_text(json.dumps(dict(runs=runs, platform=sys.platform, rows=rows), indent=1, ensure_ascii=False))
    md = ["| 언어 | 정상 편집 | 컴파일 오류 | 컴파일러가 받아들인 틀린 변경 | 근거 | 컴파일러 직접 (ms) | evc check 전체 (ms) |",
          "|---|---|---|---|---|---:|---:|"]
    for r in rows:
        if not r["available"]:
            md.append(f"| {r['name']} | 도구 없음: {', '.join(r['missing'])} | | | | | |")
            continue
        c = r["cases"]

        def cell(label, good, bad):
            return (good if c[label]["as_expected"] else bad) + ("" if c[label]["as_expected"] else " ✗")
        md.append(f"| {r['name']} | {cell('clean', '발견 없음', '발견 있음')} | {cell('native_error', '차단 (그 줄)', '놓침')} | "
                  f"{cell('wrong', '차단 (regress)', '놓침')} | {r['evidence']} | "
                  f"{c['clean']['direct_ms']} / {c['native_error']['direct_ms']} / {c['wrong']['direct_ms']} | "
                  f"{c['clean']['evc_ms']} / {c['native_error']['evc_ms']} / {c['wrong']['evc_ms']} |")
    md.append("")
    md.append(f"시간은 정상 / 컴파일 오류 / 틀린 변경 순서, 번갈아 {runs}회 실행한 중앙값이다. evc 쪽은 HEAD 쪽 결과가 "
              "캐시된 뒤의 `evc check` 전체(컴파일 검사, 변경 전 테스트 또는 계약, 정책)다.")
    (out / "languages.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))
    return 0 if all(not r["available"] or all(c["as_expected"] for c in r["cases"].values()) for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
