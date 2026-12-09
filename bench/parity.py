"""Rust as the yardstick: the same module in Rust, Python, TypeScript and Go, the same eight faults
seeded in each, and what each toolchain says about them before the code ships.

    python3 bench/parity.py [workdir]          # writes results/parity.json and results/parity.md

  Rust        cargo check, then cargo test (the reference: no evc involved)
  the others  the language's plain test run (with the tests as the change left them), and evc

The fixture is ours and small, so this shows which *classes* of fault each tool can see. It says
nothing about how often those classes occur in real work.
"""
from __future__ import annotations

import json
import os
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from evc import engine  # noqa: E402

FAULTS = [
    ("F1", "틀린 타입을 돌려준다 (테스트가 지나는 경로)"),
    ("F2", "틀린 타입을 돌려준다 (테스트가 지나지 않는 경로)"),
    ("F3", "함수의 매개변수를 늘리고 호출하는 쪽은 그대로 둔다"),
    ("F4", "계산이 틀린다 (테스트가 지나는 경로)"),
    ("F5", "출력이 달라진다 (테스트가 지나지 않는 경로)"),
    ("F6", "빈 입력을 막던 검사를 지운다"),
    ("F7", "값이 없을 수 있는 결과를 확인 없이 쓴다"),
    ("F8", "계산을 바꾸고 테스트의 기대값도 맞춰 고친다"),
]

# --- Rust -----------------------------------------------------------------------------------------
RUST = {
    "Cargo.toml": '[package]\nname = "cart"\nversion = "0.1.0"\nedition = "2021"\n',
    ".gitignore": "target/\nCargo.lock\n",
    "src/lib.rs": '''pub struct Item {
    pub name: String,
    pub price: i64,
    pub qty: i64,
}

pub fn total(items: &[Item]) -> i64 {
    let mut t = 0;
    for it in items {
        t += it.price * it.qty;
    }
    if t > 1000 {
        t -= t / 10;
    }
    t
}

pub fn label(it: &Item) -> String {
    if it.qty > 99 {
        return format!("{} (bulk)", it.name);
    }
    it.name.clone()
}

pub fn find<'a>(items: &'a [Item], name: &str) -> Option<&'a Item> {
    items.iter().find(|it| it.name == name)
}

pub fn price_of(items: &[Item], name: &str) -> i64 {
    match find(items, name) {
        Some(it) => it.price,
        None => 0,
    }
}

pub fn average(items: &[Item]) -> i64 {
    if items.is_empty() {
        return 0;
    }
    total(items) / items.len() as i64
}

pub fn summary(items: &[Item]) -> String {
    format!("{} items, avg {}", items.len(), average(items))
}

pub fn line(it: &Item) -> String {
    format!("- {}", label(it))
}
''',
    "tests/cart.rs": '''use cart::*;

fn it(name: &str, price: i64, qty: i64) -> Item {
    Item { name: name.to_string(), price, qty }
}

#[test]
fn total_small() {
    assert_eq!(total(&[it("a", 10, 2)]), 20);
}

#[test]
fn total_bulk() {
    assert_eq!(total(&[it("a", 100, 20)]), 1800);
}

#[test]
fn label_plain() {
    assert_eq!(label(&it("pen", 1, 1)), "pen");
}

#[test]
fn price_present() {
    assert_eq!(price_of(&[it("pen", 3, 1)], "pen"), 3);
}

#[test]
fn summary_empty() {
    assert!(summary(&[]).starts_with("0 items"));
}

#[test]
fn line_plain() {
    assert_eq!(line(&it("pen", 1, 1)), "- pen");
}
''',
}
RUST_FAULTS = {
    "F1": {"src/lib.rs": ("    it.name.clone()\n", "    it.qty\n")},
    "F2": {"src/lib.rs": ('        return format!("{} (bulk)", it.name);', "        return it.qty;")},
    "F3": {"src/lib.rs": ("pub fn label(it: &Item) -> String {", "pub fn label(it: &Item, _short: bool) -> String {")},
    "F4": {"src/lib.rs": ("t -= t / 10;", "t -= t / 5;")},
    "F5": {"src/lib.rs": ("{} (bulk)", "{} [bulk]")},
    "F6": {"src/lib.rs": ("    if items.is_empty() {\n        return 0;\n    }\n", "")},
    "F7": {"src/lib.rs": ("    match find(items, name) {\n        Some(it) => it.price,\n        None => 0,\n    }\n",
                          "    find(items, name).price\n")},
    "F8": {"src/lib.rs": ("t -= t / 10;", "t -= t / 5;"), "tests/cart.rs": ("1800", "1600")},
}

# --- Python ---------------------------------------------------------------------------------------
PY = {
    "cart.py": '''from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Item:
    name: str
    price: int
    qty: int


def total(items: list[Item]) -> int:
    t = 0
    for it in items:
        t += it.price * it.qty
    if t > 1000:
        t -= t // 10
    return t


def label(it: Item) -> str:
    if it.qty > 99:
        return it.name + " (bulk)"
    return it.name


def find(items: list[Item], name: str) -> Item | None:
    for it in items:
        if it.name == name:
            return it
    return None


def price_of(items: list[Item], name: str) -> int:
    it = find(items, name)
    if it is None:
        return 0
    return it.price


def average(items: list[Item]) -> int:
    if not items:
        return 0
    return total(items) // len(items)


def summary(items: list[Item]) -> str:
    try:
        avg: object = average(items)
    except Exception:
        avg = "n/a"
    return f"{len(items)} items, avg {avg}"


def line(it: Item) -> str:
    return "- " + label(it)
''',
    "tests/test_cart.py": '''from cart import Item, label, line, price_of, summary, total


def test_total_small():
    assert total([Item("a", 10, 2)]) == 20


def test_total_bulk():
    assert total([Item("a", 100, 20)]) == 1800


def test_label_plain():
    assert label(Item("pen", 1, 1)) == "pen"


def test_price_present():
    assert price_of([Item("pen", 3, 1)], "pen") == 3


def test_summary_empty():
    assert summary([]).startswith("0 items")


def test_line_plain():
    assert line(Item("pen", 1, 1)) == "- pen"
''',
}
PY_FAULTS = {
    "F1": {"cart.py": ("        return it.name + \" (bulk)\"\n    return it.name\n", "        return it.name + \" (bulk)\"\n    return it.qty\n")},
    "F2": {"cart.py": ('        return it.name + " (bulk)"', "        return it.qty")},
    "F3": {"cart.py": ("def label(it: Item) -> str:", "def label(it: Item, short: bool) -> str:")},
    "F4": {"cart.py": ("t -= t // 10", "t -= t // 5")},
    "F5": {"cart.py": ('" (bulk)"', '" [bulk]"')},
    "F6": {"cart.py": ("    if not items:\n        return 0\n    return total(items) // len(items)", "    return total(items) // len(items)")},
    "F7": {"cart.py": ("    it = find(items, name)\n    if it is None:\n        return 0\n    return it.price", "    return find(items, name).price")},
    "F8": {"cart.py": ("t -= t // 10", "t -= t // 5"), "tests/test_cart.py": ("1800", "1600")},
}

# --- TypeScript -----------------------------------------------------------------------------------
TS = {
    "package.json": '{"name": "cart", "type": "module", "scripts": {"test": "node --test"}}\n',
    "tsconfig.json": ('{"compilerOptions": {"strict": true, "noEmit": true, "module": "nodenext", "target": "es2022",\n'
                      ' "allowImportingTsExtensions": true, "types": [], "skipLibCheck": true}, "include": ["src"]}\n'),
    "src/cart.ts": '''export interface Item { name: string; price: number; qty: number }

export function total(items: Item[]): number {
  let t = 0;
  for (const it of items) t += it.price * it.qty;
  if (t > 1000) t -= t / 10;
  return t;
}

export function label(it: Item): string {
  if (it.qty > 99) {
    return it.name + " (bulk)";
  }
  return it.name;
}

export function find(items: Item[], name: string): Item | undefined {
  return items.find((it) => it.name === name);
}

export function priceOf(items: Item[], name: string): number {
  const it = find(items, name);
  if (it === undefined) return 0;
  return it.price;
}

export function average(items: Item[]): number {
  if (items.length === 0) return 0;
  return Math.floor(total(items) / items.length);
}

export function summary(items: Item[]): string {
  let avg: unknown;
  try {
    avg = average(items);
  } catch {
    avg = "n/a";
  }
  return `${items.length} items, avg ${avg}`;
}

export function line(it: Item): string {
  return "- " + label(it);
}
''',
    "test/cart.test.ts": '''import { test } from 'node:test';
import assert from 'node:assert/strict';
import { total, label, priceOf, summary, line } from '../src/cart.ts';

const it = (name: string, price: number, qty: number) => ({ name, price, qty });

test('total small', () => { assert.equal(total([it('a', 10, 2)]), 20); });
test('total bulk', () => { assert.equal(total([it('a', 100, 20)]), 1800); });
test('label plain', () => { assert.equal(label(it('pen', 1, 1)), 'pen'); });
test('price present', () => { assert.equal(priceOf([it('pen', 3, 1)], 'pen'), 3); });
test('summary empty', () => { assert.ok(summary([]).startsWith('0 items')); });
test('line plain', () => { assert.equal(line(it('pen', 1, 1)), '- pen'); });
''',
}
TS_FAULTS = {
    "F1": {"src/cart.ts": ("  }\n  return it.name;\n", "  }\n  return it.qty;\n")},
    "F2": {"src/cart.ts": ('    return it.name + " (bulk)";', "    return it.qty;")},
    "F3": {"src/cart.ts": ("export function label(it: Item): string {", "export function label(it: Item, short: boolean): string {")},
    "F4": {"src/cart.ts": ("t -= t / 10;", "t -= t / 5;")},
    "F5": {"src/cart.ts": ('" (bulk)"', '" [bulk]"')},
    "F6": {"src/cart.ts": ("  if (items.length === 0) return 0;\n", "")},
    "F7": {"src/cart.ts": ("  const it = find(items, name);\n  if (it === undefined) return 0;\n  return it.price;", "  return find(items, name).price;")},
    "F8": {"src/cart.ts": ("t -= t / 10;", "t -= t / 5;"), "test/cart.test.ts": ("1800", "1600")},
}

# --- Go -------------------------------------------------------------------------------------------
GO = {
    "go.mod": "module example.com/cart\n\ngo 1.21\n",
    "cart.go": '''package cart

import "fmt"

type Item struct {
	Name  string
	Price int
	Qty   int
}

func Total(items []Item) int {
	t := 0
	for _, it := range items {
		t += it.Price * it.Qty
	}
	if t > 1000 {
		t -= t / 10
	}
	return t
}

func Label(it Item) string {
	if it.Qty > 99 {
		return it.Name + " (bulk)"
	}
	return it.Name
}

func Find(items []Item, name string) *Item {
	for i := range items {
		if items[i].Name == name {
			return &items[i]
		}
	}
	return nil
}

func PriceOf(items []Item, name string) int {
	it := Find(items, name)
	if it == nil {
		return 0
	}
	return it.Price
}

func Average(items []Item) int {
	if len(items) == 0 {
		return 0
	}
	return Total(items) / len(items)
}

func Summary(items []Item) string {
	return fmt.Sprintf("%d items, avg %d", len(items), Average(items))
}

func Line(it Item) string {
	return "- " + Label(it)
}
''',
    "cart_test.go": '''package cart

import (
	"strings"
	"testing"
)

func TestTotalSmall(t *testing.T) {
	if got := Total([]Item{{"a", 10, 2}}); got != 20 {
		t.Fatalf("got %d", got)
	}
}

func TestTotalBulk(t *testing.T) {
	if got := Total([]Item{{"a", 100, 20}}); got != 1800 {
		t.Fatalf("got %d", got)
	}
}

func TestLabelPlain(t *testing.T) {
	if Label(Item{"pen", 1, 1}) != "pen" {
		t.Fatal("label")
	}
}

func TestPricePresent(t *testing.T) {
	if PriceOf([]Item{{"pen", 3, 1}}, "pen") != 3 {
		t.Fatal("price")
	}
}

func TestSummaryEmpty(t *testing.T) {
	if !strings.HasPrefix(Summary(nil), "0 items") {
		t.Fatal("summary")
	}
}

func TestLinePlain(t *testing.T) {
	if Line(Item{"pen", 1, 1}) != "- pen" {
		t.Fatal("line")
	}
}
''',
}
GO_FAULTS = {
    "F1": {"cart.go": ("\t}\n\treturn it.Name\n}", "\t}\n\treturn it.Qty\n}")},
    "F2": {"cart.go": ('\t\treturn it.Name + " (bulk)"', "\t\treturn it.Qty")},
    "F3": {"cart.go": ("func Label(it Item) string {", "func Label(it Item, short bool) string {")},
    "F4": {"cart.go": ("t -= t / 10", "t -= t / 5")},
    "F5": {"cart.go": ('" (bulk)"', '" [bulk]"')},
    "F6": {"cart.go": ("\tif len(items) == 0 {\n\t\treturn 0\n\t}\n\treturn Total(items) / len(items)", "\treturn Total(items) / len(items)")},
    "F7": {"cart.go": ("\tit := Find(items, name)\n\tif it == nil {\n\t\treturn 0\n\t}\n\treturn it.Price", "\treturn Find(items, name).Price")},
    "F8": {"cart.go": ("t -= t / 10", "t -= t / 5"), "cart_test.go": ("1800", "1600")},
}


def sh(cmd, cwd, env=None, timeout=600):
    t0 = time.time()
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, errors="replace", timeout=timeout,
                       env={**os.environ, **(env or {})})
    return p.returncode, p.stdout + p.stderr, round(time.time() - t0, 2)


def repo(work: Path, name: str, files: dict) -> Path:
    d = work / name
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    for rel, text in files.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(text)
    for args in (["init", "-q", "-b", "main"], ["config", "user.name", "bench"],
                 ["config", "user.email", "bench@example.invalid"], ["add", "-A"], ["commit", "-q", "-m", "base"]):
        subprocess.run(["git", "-C", str(d), *args], check=True, capture_output=True)
    return d


def apply(d: Path, patch: dict):
    for rel, (old, new) in patch.items():
        text = (d / rel).read_text()
        assert old in text, (rel, old)
        (d / rel).write_text(text.replace(old, new, 1))


def reset(d: Path):
    subprocess.run(["git", "-C", str(d), "checkout", "-q", "--", "."], check=True)


def rust(work: Path):
    if not shutil.which("cargo"):
        return None
    d = repo(work, "rust", RUST)
    env = {"CARGO_NET_OFFLINE": "true"}
    sh(["cargo", "test", "-q"], d, env)                     # build once: the timings below are incremental
    rows = {}
    for f, _ in FAULTS:
        apply(d, RUST_FAULTS[f])
        rc, out, s = sh(["cargo", "check", "-q", "--all-targets"], d, env)
        if rc != 0:
            code = next((w for w in out.replace("]", "[").split("[") if w.startswith("E0") and len(w) == 5), "")
            rows[f] = dict(verdict="compile", by="cargo check", seconds=s, note=code)
        else:
            rc, out, s2 = sh(["cargo", "test", "-q"], d, env)
            rows[f] = dict(verdict="test" if rc != 0 else "silent", by="cargo test", seconds=round(s + s2, 2), note="")
        reset(d)
    return rows


def with_evc(work: Path, name: str, files: dict, faults: dict, plain_cmd, env=None):
    d = repo(work, name, files)
    os.environ.update(env or {})
    apply(d, faults["F5"])
    engine.check(d)                                         # fill the caches: the timings below are warm
    reset(d)
    rows = {}
    for f, _ in FAULTS:
        apply(d, faults[f])
        rc, _, _ = sh(plain_cmd, d)
        r = engine.check(d)
        ds = r["_diags"]
        gate = "block" if any(x.gate == "block" for x in ds) else "confirm" if any(x.gate == "confirm" for x in ds) \
            else "inform" if any(x.kind != "note" for x in ds) else "silent"
        kinds = sorted({x.kind for x in ds if x.gate == gate and x.kind != "note"}) if gate != "silent" else []
        rows[f] = dict(verdict=gate, kinds=kinds, seconds=r["seconds"], plain_tests="fail" if rc != 0 else "pass",
                       codes=sorted({x.to_json()["code"] for x in ds if x.kind != "note"}))
        reset(d)
    return rows


def main():
    work = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/evc-parity").resolve()
    work.mkdir(parents=True, exist_ok=True)
    py = os.environ.get("EVC_PYTHON") or sys.executable
    os.environ["EVC_PYTHON"] = py
    os.environ.setdefault("GOFLAGS", "-mod=mod")
    res = {"rust": rust(work)}
    res["python"] = with_evc(work, "python", PY, PY_FAULTS, [py, "-m", "pytest", "-q", "-p", "no:cacheprovider"])
    has_mypy = subprocess.run([py, "-m", "mypy", "--version"], capture_output=True).returncode == 0
    if has_mypy:
        res["python+mypy"] = with_evc(work, "python-mypy", dict(PY, **{"mypy.ini": "[mypy]\nfiles = cart.py\n"}), PY_FAULTS,
                                      [py, "-m", "pytest", "-q", "-p", "no:cacheprovider"])
    if shutil.which("node") and shutil.which("tsc"):
        res["typescript"] = with_evc(work, "typescript", TS, TS_FAULTS, ["node", "--test"])
    if shutil.which("go"):
        res["go"] = with_evc(work, "go", GO, GO_FAULTS, ["go", "test", "./..."])
    res = {k: v for k, v in res.items() if v}

    out = ROOT / "results"
    (out / "parity.json").write_text(json.dumps(dict(faults=FAULTS, results=res), indent=1, ensure_ascii=False))

    def cell(lang, f):
        r = res[lang][f]
        if lang == "rust":
            return {"compile": f"컴파일 오류 {r['note']}".strip(), "test": "테스트 실패", "silent": "—"}[r["verdict"]]
        word = {"block": "차단", "confirm": "사람 확인", "inform": "알림", "silent": "—"}[r["verdict"]]
        return word + (f" ({', '.join(r['kinds'])})" if r["kinds"] else "")

    langs = list(res)
    lines = ["| 결함 | " + " | ".join(langs) + " |", "| --- |" + " --- |" * len(langs)]
    for f, desc in FAULTS:
        lines.append(f"| {f} {desc} | " + " | ".join(cell(l, f) for l in langs) + " |")
    lines += ["", "| | " + " | ".join(langs) + " |", "| --- |" + " ---: |" * len(langs)]
    seen = {l: sum(res[l][f]["verdict"] != "silent" for f, _ in FAULTS) for l in langs}
    stopped = {l: sum(res[l][f]["verdict"] in ("compile", "test", "block", "confirm") for f, _ in FAULTS) for l in langs}
    lines.append("| 무언가 알려 준 결함 (8개 중) | " + " | ".join(str(seen[l]) for l in langs) + " |")
    lines.append("| 그중 멈춰 세운 것 (차단 또는 사람 확인) | " + " | ".join(str(stopped[l]) for l in langs) + " |")
    lines.append("| 테스트만 돌렸을 때 실패한 결함 | " + " | ".join(
        "" if l == "rust" else str(sum(res[l][f]["plain_tests"] == "fail" for f, _ in FAULTS)) for l in langs) + " |")
    lines.append("| 검사 한 번의 중앙값 (초) | " + " | ".join(
        f"{statistics.median(res[l][f]['seconds'] for f, _ in FAULTS):.2f}" for l in langs) + " |")
    (out / "parity.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
