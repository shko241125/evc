"""Build `demo-cart`: a small repository with an UNCOMMITTED change, for trying evc by hand.

    python3 fixtures/make_demo.py /tmp/demo-cart

HEAD is a cart library with an ordinary test suite. The working copy holds the
kind of change an agent hands in for "give 10% off lines of 10 units or more":

  src/cart/core.py     total() now applies the discount                    -> intended behaviour change
                       average_unit_price() lost its zero guard            -> crash that no test notices
  src/cart/report.py   export_csv() gained a column                        -> no test reaches it
  tests/test_core.py   test_total_bulk expectation rewritten (1350 -> 1230) -> the change edited the test that pinned it
                       test_average deleted                                 -> tests weakened
  tests/test_bulk.py   a new test written together with the change         -> not evidence

A self-made fixture: it shows what each finding looks like, not how often real code triggers it.
"""
import importlib.util
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("make_toycart", HERE / "make_toycart.py")
toy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(toy)

BASE = dict(toy.FILES_1)
BASE["tests/test_core.py"] = BASE["tests/test_core.py"].replace(
    "def test_total_is_positive_for_bulk():\n    assert total(bulk_cart) > 0\n",
    "def test_total_bulk():\n    assert total(bulk_cart) == 1350\n")
assert "test_total_bulk" in BASE["tests/test_core.py"]

CHANGE = dict(toy.FILES_2)
CHANGE["tests/test_core.py"] = BASE["tests/test_core.py"].replace(
    "assert total(bulk_cart) == 1350", "assert total(bulk_cart) == 1230").replace(
    "def test_average():\n    assert average_unit_price(small_cart) == 150\n\n\n", "")
assert "test_average" not in CHANGE["tests/test_core.py"]


def run(d, *args):
    subprocess.run(["git", "-C", str(d), *args], check=True, capture_output=True)


def write(d, files):
    for rel, text in files.items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


def build(d: Path):
    if (d / ".git").exists():
        sys.exit(f"{d} already exists")
    d.mkdir(parents=True)
    run(d, "init", "-q", "-b", "main")
    run(d, "config", "user.name", "fixture")
    run(d, "config", "user.email", "fixture@example.invalid")
    (d / ".gitignore").write_text(".venv/\n*.egg-info/\n__pycache__/\n")
    write(d, BASE)
    run(d, "add", "-A")
    run(d, "commit", "-q", "-m", "Cart library")
    write(d, CHANGE)          # left uncommitted on purpose
    print(f"built {d}: HEAD is clean code, the working copy holds the change. Next:")
    print(f"  cd {d} && python3 -m venv .venv && .venv/bin/pip install -q pytest && evc check")


if __name__ == "__main__":
    build(Path(sys.argv[1]))
