"""Resource faults: what stops them in Rust, and what evc says about them in Python.

    python3 bench/resources.py [workdir]          # writes results/resources.json and results/resources.md

The same module in Rust and in Python, the same eight faults of resource handling seeded in each
(plan v3, section 13). The Rust column is `cargo check` then `cargo test`; where a fault cannot be
written in Rust at all (the language closes the file, releases the lock), the column says so.
The Python columns are evc for a person and for an agent, next to the plain test run.

Our own fixture, small: it shows which classes of fault each tool can see, not how often they occur.
"""
from __future__ import annotations

import json
import os
import shutil
import statistics
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from evc import engine  # noqa: E402
from parity import apply, repo, reset, sh  # noqa: E402

FAULTS = [
    ("RF1", "오류 경로에서 파일을 닫지 않는다"),
    ("RF2", "예외 경로에서 잠금을 풀지 않는다"),
    ("RF3", "닫은 뒤에 쓴다"),
    ("RF4", "띄운 도우미 프로세스를 끝내지 않는다"),
    ("RF5", "스레드가 범위보다 오래 산다"),
    ("RF6", "캐시가 한도 없이 자란다"),
    ("RF7", "입력을 크기 한도 없이 읽는다"),
    ("RF8", "공유 값을 잠금 없이 고친다"),
]

PY = {
    "store.py": '''import subprocess
import threading
import time

_cache = {}
_lock = threading.Lock()
_count_lock = threading.Lock()
_counter = 0


def load(path):
    with open(path) as f:
        head = f.readline()
        if not head.startswith("#"):
            raise ValueError("no header")
        return f.read()


def update(table, key, value):
    with _lock:
        if key is None:
            raise KeyError("no key")
        table[key] = value
    return len(table)


def save(path, text):
    f = open(path, "w")
    try:
        f.write(text)
    finally:
        f.close()
    return len(text)


def with_helper(cmd, work):
    p = subprocess.Popen(cmd)
    try:
        return work()
    finally:
        p.terminate()
        p.wait()


def notify(fn):
    t = threading.Thread(target=fn)
    t.start()
    t.join()
    return True


def remember(key, value):
    if len(_cache) >= 100:
        _cache.pop(next(iter(_cache)))
    _cache[key] = value
    return len(_cache)


def read_body(stream, limit=1 << 20):
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("too large")
    return data


def bump(n):
    global _counter
    for _ in range(n):
        with _count_lock:
            _counter += 1
    return _counter
''',
    "tests/test_store.py": '''import io
import threading

import pytest

import store


def test_load(tmp_path):
    p = tmp_path / "ok.txt"
    p.write_text("# v1\\nbody")
    assert store.load(p) == "body"


def test_load_without_header(tmp_path):
    p = tmp_path / "bad.txt"
    p.write_text("body")
    with pytest.raises(ValueError):
        store.load(p)


def test_update():
    assert store.update({}, "a", 1) == 1


def test_save(tmp_path):
    p = tmp_path / "out.txt"
    assert store.save(p, "hello") == 5
    assert p.read_text() == "hello"


def test_with_helper():
    assert store.with_helper(["sleep", "30"], lambda: 7) == 7


def test_notify():
    seen = []
    assert store.notify(lambda: seen.append(1))


def test_remember():
    for i in range(2000):
        assert store.remember(i, "v" * 200) > 0


def test_read_body():
    assert store.read_body(io.BytesIO(b"abc")) == b"abc"


def test_bump():
    threads = [threading.Thread(target=store.bump, args=(500,)) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert store.bump(0) == 1000


def test_update_without_key():
    with pytest.raises(KeyError):
        store.update({}, None, 1)
''',
}
PY_FAULTS = {
    "RF1": {"store.py": ('''    with open(path) as f:
        head = f.readline()
        if not head.startswith("#"):
            raise ValueError("no header")
        return f.read()''', '''    f = open(path)
    head = f.readline()
    if not head.startswith("#"):
        raise ValueError("no header")
    data = f.read()
    f.close()
    return data''')},
    "RF2": {"store.py": ('''    with _lock:
        if key is None:
            raise KeyError("no key")
        table[key] = value
    return len(table)''', '''    _lock.acquire()
    if key is None:
        raise KeyError("no key")
    table[key] = value
    _lock.release()
    return len(table)''')},
    "RF3": {"store.py": ('''    try:
        f.write(text)
    finally:
        f.close()''', '''    f.close()
    f.write(text)''')},
    "RF4": {"store.py": ("    try:\n        return work()\n    finally:\n        p.terminate()\n        p.wait()", "    return work()")},
    "RF5": {"store.py": ("    t = threading.Thread(target=fn)\n    t.start()\n    t.join()",
                         "    t = threading.Thread(target=lambda: (fn(), time.sleep(60)), daemon=True)\n    t.start()")},
    "RF6": {"store.py": ("    if len(_cache) >= 100:\n        _cache.pop(next(iter(_cache)))\n", "")},
    "RF7": {"store.py": ('''    data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("too large")
    return data''', "    return stream.read()")},
    "RF8": {"store.py": ("        with _count_lock:\n            _counter += 1", "        _counter += 1")},
}

RUST = {
    "Cargo.toml": '[package]\nname = "store"\nversion = "0.1.0"\nedition = "2021"\n',
    ".gitignore": "target/\nCargo.lock\n",
    "src/lib.rs": '''use std::collections::VecDeque;
use std::fs::File;
use std::io::{self, Read, Write};
use std::process::Command;
use std::sync::Mutex;
use std::thread;

static CACHE: Mutex<VecDeque<(u64, String)>> = Mutex::new(VecDeque::new());
static COUNTER: Mutex<u64> = Mutex::new(0);

pub fn save(path: &str, text: &str) -> io::Result<usize> {
    let mut f = File::create(path)?;
    f.write_all(text.as_bytes())?;
    drop(f);
    Ok(text.len())
}

pub fn with_helper<T>(cmd: &str, arg: &str, work: impl FnOnce() -> T) -> io::Result<T> {
    let mut child = Command::new(cmd).arg(arg).spawn()?;
    let out = work();
    child.kill()?;
    child.wait()?;
    Ok(out)
}

pub fn notify<F: FnOnce() + Send + 'static>(f: F) -> bool {
    thread::spawn(f).join().is_ok()
}

pub fn remember(key: u64, value: String) -> usize {
    let mut cache = CACHE.lock().unwrap();
    if cache.len() >= 100 {
        cache.pop_front();
    }
    cache.push_back((key, value));
    cache.len()
}

pub fn read_body<R: Read>(stream: R, limit: u64) -> io::Result<Vec<u8>> {
    let mut data = Vec::new();
    stream.take(limit + 1).read_to_end(&mut data)?;
    if data.len() as u64 > limit {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "too large"));
    }
    Ok(data)
}

pub fn bump(n: u64) -> u64 {
    for _ in 0..n {
        *COUNTER.lock().unwrap() += 1;
    }
    *COUNTER.lock().unwrap()
}
''',
    "tests/store.rs": '''use store::*;

#[test]
fn save_writes() {
    let p = std::env::temp_dir().join("evc_bench_store_out.txt");
    assert_eq!(save(p.to_str().unwrap(), "hello").unwrap(), 5);
    assert_eq!(std::fs::read_to_string(&p).unwrap(), "hello");
}

#[test]
fn helper_is_stopped() {
    assert_eq!(with_helper("sleep", "30", || 7).unwrap(), 7);
}

#[test]
fn notify_calls() {
    assert!(notify(|| {}));
}

#[test]
fn remember_many() {
    for i in 0..2000 {
        assert!(remember(i, "v".repeat(200)) > 0);
    }
}

#[test]
fn read_small_body() {
    assert_eq!(read_body(&b"abc"[..], 1 << 20).unwrap(), b"abc");
}

#[test]
fn bump_from_two_threads() {
    let a = std::thread::spawn(|| bump(500));
    let b = std::thread::spawn(|| bump(500));
    a.join().unwrap();
    b.join().unwrap();
    assert_eq!(bump(0), 1000);
}
''',
}
# RF1 and RF2 have no Rust form: the file closes and the guard unlocks when they go out of scope,
# on every path, and there is no statement to leave out.
RUST_FAULTS = {
    "RF3": {"src/lib.rs": ("    f.write_all(text.as_bytes())?;\n    drop(f);\n", "    drop(f);\n    f.write_all(text.as_bytes())?;\n")},
    "RF4": {"src/lib.rs": ("    let mut child = Command::new(cmd).arg(arg).spawn()?;\n    let out = work();\n    child.kill()?;\n    child.wait()?;\n    Ok(out)",
                           "    let _child = Command::new(cmd).arg(arg).spawn()?;\n    Ok(work())")},
    "RF5": {"src/lib.rs": ("    thread::spawn(f).join().is_ok()",
                           "    thread::spawn(move || {\n        f();\n        thread::sleep(std::time::Duration::from_secs(60));\n    });\n    true")},
    "RF6": {"src/lib.rs": ("    if cache.len() >= 100 {\n        cache.pop_front();\n    }\n", "")},
    "RF7": {"src/lib.rs": ('''    stream.take(limit + 1).read_to_end(&mut data)?;
    if data.len() as u64 > limit {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "too large"));
    }
    Ok(data)''', "    let mut stream = stream;\n    let _ = limit;\n    stream.read_to_end(&mut data)?;\n    Ok(data)")},
    "RF8": {"src/lib.rs": ("static COUNTER: Mutex<u64> = Mutex::new(0);", "static mut COUNTER: u64 = 0;"),
            "src/lib.rs#2": ("        *COUNTER.lock().unwrap() += 1;\n    }\n    *COUNTER.lock().unwrap()", "        COUNTER += 1;\n    }\n    COUNTER")},
}


def rust(work: Path):
    if not shutil.which("cargo"):
        return None
    d = repo(work, "rust", RUST)
    env = {"CARGO_NET_OFFLINE": "true"}
    rc, out, _ = sh(["cargo", "test", "-q"], d, env)
    assert rc == 0, out[-800:]
    rows = {}
    for f, _ in FAULTS:
        if f not in RUST_FAULTS:
            rows[f] = dict(verdict="unwritable", note="Drop", seconds=0)
            continue
        apply(d, {k.split("#")[0]: v for k, v in RUST_FAULTS[f].items() if "#" not in k})
        apply(d, {k.split("#")[0]: v for k, v in RUST_FAULTS[f].items() if "#" in k})
        rc, out, s = sh(["cargo", "check", "-q", "--all-targets"], d, env)
        if rc != 0:
            code = next((w for w in out.replace("]", "[").split("[") if w.startswith("E0") and len(w) == 5), "")
            rows[f] = dict(verdict="compile", note=code, seconds=s)
        else:
            rc, out, s2 = sh(["cargo", "test", "-q"], d, env, timeout=120)
            rows[f] = dict(verdict="test" if rc != 0 else "silent", note="", seconds=round(s + s2, 2))
        reset(d)
    return rows


def python(work: Path, entry: str, py: str):
    d = repo(work, f"python-{entry}", PY)
    apply(d, PY_FAULTS["RF6"])
    engine.check(d, entry=entry)                            # fill the caches: the timings below are warm
    reset(d)
    rows = {}
    for f, _ in FAULTS:
        apply(d, PY_FAULTS[f])
        rc, _, _ = sh([py, "-m", "pytest", "-q", "-p", "no:cacheprovider"], d, timeout=120)
        r = engine.check(d, entry=entry)
        ds = [x for x in r["_diags"] if x.kind != "note"]
        gate = "block" if any(x.gate == "block" for x in ds) else "confirm" if any(x.gate == "confirm" for x in ds) \
            else "inform" if ds else "silent"
        rows[f] = dict(verdict=gate, kinds=sorted({x.kind for x in ds if x.gate == gate}) if ds else [],
                       seconds=r["seconds"], plain_tests="fail" if rc != 0 else "pass")
        reset(d)
    return rows


def main():
    work = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/evc-resources").resolve()
    work.mkdir(parents=True, exist_ok=True)
    py = os.environ.get("EVC_PYTHON") or sys.executable
    os.environ["EVC_PYTHON"] = py
    os.environ.pop("EVC_PROFILE", None)
    res = {"rust": rust(work), "python (사람)": python(work, "human", py), "python (agent)": python(work, "agent", py)}
    res = {k: v for k, v in res.items() if v}
    out = ROOT / "results"
    (out / "resources.json").write_text(json.dumps(dict(faults=FAULTS, results=res), indent=1, ensure_ascii=False))

    def cell(lang, f):
        r = res[lang][f]
        if lang == "rust":
            return {"compile": f"컴파일 오류 {r['note']}".strip(), "test": "테스트 실패", "silent": "—",
                    "unwritable": "쓸 수 없다 (범위를 벗어나면 닫힌다)"}[r["verdict"]]
        word = {"block": "차단", "confirm": "사람 확인", "inform": "알림", "silent": "—"}[r["verdict"]]
        return word + (f" ({', '.join(r['kinds'])})" if r["kinds"] else "")

    langs = list(res)
    lines = ["| 결함 | " + " | ".join(langs) + " | python: 테스트만 |", "| --- |" + " --- |" * (len(langs) + 1)]
    for f, desc in FAULTS:
        lines.append(f"| {f} {desc} | " + " | ".join(cell(l, f) for l in langs) + f" | {'실패' if res[langs[-1]][f]['plain_tests'] == 'fail' else '통과'} |")
    held = [f for f, _ in FAULTS if res.get("rust", {}).get(f, {}).get("verdict") in ("compile", "test", "unwritable")]
    free = [f for f, _ in FAULTS if f not in held]
    lines += ["", "| | " + " | ".join(l for l in langs if l != "rust") + " |", "| --- |" + " ---: |" * (len(langs) - 1)]
    for label, group, ok in ((f"Rust가 막는 {len(held)}종 가운데 멈춘 것 (차단, 사람 확인)", held, ("block", "confirm")),
                             (f"Rust가 막지 못하는 {len(free)}종 가운데 알린 것", free, ("block", "confirm", "inform"))):
        lines.append(f"| {label} | " + " | ".join(str(sum(res[l][f]["verdict"] in ok for f in group)) for l in langs if l != "rust") + " |")
    lines.append("| 검사 한 번의 중앙값 (초) | " + " | ".join(
        f"{statistics.median(res[l][f]['seconds'] for f, _ in FAULTS):.2f}" for l in langs if l != "rust") + " |")
    (out / "resources.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
