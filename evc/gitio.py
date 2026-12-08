"""Read-only git access. evc never writes to the user's working tree or index."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
TEST_DIRS = {"tests", "test", "testing"}


def git(root, *args, check=True):
    # --no-optional-locks: a background reader must not rewrite the index (`git status` otherwise may).
    p = subprocess.run(["git", "--no-optional-locks", "-C", str(root), *args], capture_output=True, text=True,
                       errors="replace")
    if check and p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {p.stderr.strip()[:300]}")
    return p.stdout


def repo_root(start="."):
    try:
        return Path(git(start, "rev-parse", "--show-toplevel").strip())
    except RuntimeError:
        return None


def head_sha(root):
    return git(root, "rev-parse", "HEAD").strip()


def changed_paths(root):
    """Uncommitted change against HEAD: [(status, path)] with status M, A (new, incl. untracked) or D."""
    out = git(root, "status", "--porcelain=v1", "--untracked-files=all", "-z")
    res, items, i = [], out.split("\0"), 0
    while i < len(items):
        entry = items[i]
        i += 1
        if len(entry) < 4:
            continue
        xy, path = entry[:2], entry[3:]
        if xy[0] in "RC":          # rename/copy: the next item is the old path
            old = items[i] if i < len(items) else ""
            i += 1
            res.append(("D", old))
            res.append(("A", path))
        elif "D" in xy:
            res.append(("D", path))
        elif xy == "??" or "A" in xy:
            res.append(("A", path))
        else:
            res.append(("M", path))
    return [(s, p) for s, p in res if not p.startswith(".evc/")]


def show_head(root, path):
    """File content at HEAD, or None if it did not exist."""
    p = subprocess.run(["git", "--no-optional-locks", "-C", str(root), "show", f"HEAD:{path}"], capture_output=True, text=True,
                       errors="replace")
    return p.stdout if p.returncode == 0 else None


def head_hunks(root, path):
    """Changed line ranges in the working copy: [(start, count)]; count 0 marks a pure deletion at `start`."""
    out = git(root, "diff", "-U0", "HEAD", "--", path, check=False)
    hunks = []
    for line in out.splitlines():
        m = HUNK.match(line)
        if m:
            hunks.append((int(m.group(3)), int(m.group(4)) if m.group(4) is not None else 1))
    return hunks


def in_test_dir(path: str) -> bool:
    return bool(set(x.lower() for x in Path(path).parts[:-1]) & TEST_DIRS)


def named_like_test(path: str) -> bool:
    name = Path(path).name
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def is_conftest(path: str) -> bool:
    return Path(path).name == "conftest.py"


def is_test_path(path: str) -> bool:
    """By name alone. The engine refines this with the file's content (see engine.test_side)."""
    return in_test_dir(path) or named_like_test(path) or is_conftest(path)
