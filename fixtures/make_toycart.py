"""Build the self-made fixture repository `toycart` (three commits).

It exists only to check that the spike's machinery works end to end. Numbers
measured on it say nothing about real code and are never reported as Phase 0
results.

  commit 1  base: a small cart library with an ordinary, incomplete test suite
  commit 2  "bulk discount" change, the kind an agent would hand in. It contains
            an intended behaviour change (total), an unintended crash that the
            existing tests swallow (average_unit_price), a changed function no
            test reaches (export_csv) and a config change.
  commit 3  docs and CI only
"""
import subprocess
import sys
from pathlib import Path

FILES_1 = {
    "pyproject.toml": '''[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "toycart"
version = "0.1.0"
requires-python = ">=3.10"

[project.optional-dependencies]
test = ["pytest"]

[tool.setuptools.packages.find]
where = ["src"]

[tool.pytest.ini_options]
testpaths = ["tests"]
''',
    "README.md": "# toycart\n\nFixture for the evc Phase 0 spike.\n",
    "settings.toml": "currency = \"KRW\"\n",
    "src/cart/__init__.py": "from .core import Item, line_total, total, average_unit_price, split_bill, parse_qty\n",
    "src/cart/core.py": '''"""Cart arithmetic. All money is in integer cents."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Item:
    price: int
    qty: int


def line_total(item):
    """Return price times quantity for one line."""
    return item.price * item.qty


def total(items):
    """Return the sum of all line totals."""
    result = 0
    for item in items:
        result += line_total(item)
    return result


def average_unit_price(items):
    """Return the average price per unit over the whole cart, 0 for a cart with no units."""
    units = sum(item.qty for item in items)
    if units == 0:
        return 0
    return total(items) // units


def split_bill(amount, people):
    """Split `amount` cents among `people` payers.

    The shares differ by at most one cent, earlier payers get the larger
    shares, and the shares always add up to `amount`.
    """
    if people < 1:
        raise ValueError("people must be at least 1")
    share, rest = divmod(amount, people)
    return [share + 1 if i < rest else share for i in range(people)]


def parse_qty(text):
    """Parse a quantity field such as "3", " 3 " or "x3". Negative or empty input raises ValueError."""
    text = text.strip().lstrip("x")
    if not text.isdigit():
        raise ValueError(f"bad quantity: {text!r}")
    return int(text)
''',
    "src/cart/report.py": '''"""Text and CSV output."""
from .core import average_unit_price, total


def render_summary(items):
    """Return a one-line summary of the cart."""
    try:
        avg = average_unit_price(items)
    except Exception:  # defensive: a summary must never break the page
        avg = None
    return f"total={total(items)} avg={avg if avg is not None else 'n/a'}"


def export_csv(items):
    """Return the cart as CSV text with a header row."""
    rows = ["price,qty"]
    for item in items:
        rows.append(f"{item.price},{item.qty}")
    return "\\n".join(rows)
''',
    "tests/__init__.py": "",
    "tests/fixtures.py": '''from cart import Item

small_cart = [Item(price=100, qty=2), Item(price=250, qty=1)]
bulk_cart = [Item(price=100, qty=12), Item(price=50, qty=3)]
zero_qty_cart = [Item(price=10, qty=0)]
''',
    "tests/test_core.py": '''import pytest

from cart import Item, average_unit_price, line_total, parse_qty, split_bill, total

from .fixtures import bulk_cart, small_cart


def test_line_total():
    assert line_total(Item(price=100, qty=3)) == 300


def test_total_small():
    assert total(small_cart) == 450


def test_total_is_positive_for_bulk():
    assert total(bulk_cart) > 0


def test_average():
    assert average_unit_price(small_cart) == 150


def test_split_bill_even():
    assert split_bill(900, 3) == [300, 300, 300]


def test_split_bill_rejects_zero():
    with pytest.raises(ValueError):
        split_bill(100, 0)


def test_parse_qty():
    assert parse_qty(" 3 ") == 3
''',
    "tests/test_report.py": '''from cart.report import render_summary

from .fixtures import small_cart, zero_qty_cart


def test_summary_mentions_total():
    assert "total=450" in render_summary(small_cart)


def test_summary_of_empty_lines_does_not_break():
    assert render_summary(zero_qty_cart).startswith("total=0")
''',
}

CORE_2 = FILES_1["src/cart/core.py"].replace(
    '''def total(items):
    """Return the sum of all line totals."""
    result = 0
    for item in items:
        result += line_total(item)
    return result
''',
    '''BULK_QTY = 10
BULK_RATE = 0.1


def bulk_rate(item):
    """Return the discount rate of one line: BULK_RATE from BULK_QTY units up, else 0."""
    if item.qty >= BULK_QTY:
        return BULK_RATE
    return 0.0


def total(items):
    """Return the sum of all line totals after the bulk discount."""
    result = 0
    for item in items:
        result += round(line_total(item) * (1 - bulk_rate(item)))
    return result
''').replace(
    '''    units = sum(item.qty for item in items)
    if units == 0:
        return 0
    return total(items) // units
''',
    '''    units = sum(item.qty for item in items)
    return total(items) // units
''')

REPORT_2 = FILES_1["src/cart/report.py"].replace(
    '''    rows = ["price,qty"]
    for item in items:
        rows.append(f"{item.price},{item.qty}")
''',
    '''    rows = ["price,qty,discount"]
    for item in items:
        rows.append(f"{item.price},{item.qty},{bulk_rate(item)}")
''').replace("from .core import average_unit_price, total", "from .core import average_unit_price, bulk_rate, total")

FILES_2 = {
    "src/cart/core.py": CORE_2,
    "src/cart/report.py": REPORT_2,
    "settings.toml": "currency = \"KRW\"\nbulk_discount = true\n",
    # The author of the change also adds a test of their own. It is not a carrier: it did not exist before.
    "tests/test_bulk.py": '''from cart import Item, total


def test_bulk_discount_applies():
    assert total([Item(price=100, qty=10)]) == 900
''',
}

FILES_3 = {
    "README.md": "# toycart\n\nFixture for the evc Phase 0 spike.\n\nBulk orders get 10% off.\n",
    ".github/workflows/ci.yml": "name: ci\non: [push]\njobs: {}\n",
}


def run(d, *args):
    subprocess.run(["git", "-C", str(d), *args], check=True, capture_output=True)


def build(d: Path):
    if (d / ".git").exists():
        return
    d.mkdir(parents=True, exist_ok=True)
    run(d, "init", "-q", "-b", "main")
    run(d, "config", "user.name", "fixture")
    run(d, "config", "user.email", "fixture@example.invalid")
    (d / ".gitignore").write_text(".evc-venv/\n*.egg-info/\n__pycache__/\n")
    for msg, files in [("Cart library", FILES_1),
                       ("Apply a 10% bulk discount to lines of 10 units or more", FILES_2),
                       ("Document the bulk discount", FILES_3)]:
        for rel, text in files.items():
            p = d / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        run(d, "add", "-A")
        run(d, "commit", "-q", "-m", msg)


if __name__ == "__main__":
    build(Path(sys.argv[1]))
