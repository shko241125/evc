"""`evc watch`: re-check when files change and print findings in a problem-matcher format.

VS Code (and Cursor) turn those lines into inline squiggles through a task with
a background problem matcher, with no extension to install. `evc init --vscode`
writes that task.
"""
from __future__ import annotations

import time
from pathlib import Path

from . import engine, render
from .gitio import git

BEGIN, END = "[evc] check started", "[evc] check finished"

VSCODE_TASK = {
    "version": "2.0.0",
    "tasks": [{
        "label": "evc: watch",
        "type": "shell",
        "command": "evc watch",
        "isBackground": True,
        "presentation": {"reveal": "never", "panel": "dedicated"},
        "runOptions": {"runOn": "folderOpen"},
        "problemMatcher": {
            "owner": "evc",
            "fileLocation": ["relative", "${workspaceFolder}"],
            "pattern": {"regexp": "^(.+?):(\\d+):(\\d+): (error|warning|info): (.*)$",
                        "file": 1, "line": 2, "column": 3, "severity": 4, "message": 5},
            "background": {"activeOnStart": True, "beginsPattern": "^\\[evc\\] check started",
                           "endsPattern": "^\\[evc\\] check finished"},
        },
    }],
}


def _fingerprint(root: Path):
    """Cheap change detector: mtimes of the tracked and untracked (not ignored) Python files."""
    out = git(root, "ls-files", "-co", "--exclude-standard", "*.py", check=False)
    fp = []
    for rel in out.splitlines():
        try:
            fp.append((rel, (root / rel).stat().st_mtime_ns))
        except OSError:
            fp.append((rel, 0))
    return hash(tuple(fp)), git(root, "rev-parse", "HEAD", check=False).strip()


def run_once(root: Path, budget: float):
    print(BEGIN, flush=True)
    try:
        report = engine.check(root, budget=budget)
        for line in render.problem_lines(report):
            print(line, flush=True)
        n = len(report["_diags"])
    except Exception as e:
        print(f"[evc] check failed: {e!r}", flush=True)
        n = -1
    print(f"{END} ({n} findings)", flush=True)


def watch(root: Path, budget: float = 60.0, interval: float = 0.7, settle: float = 0.5):
    last = None
    while True:
        fp = _fingerprint(root)
        if fp != last:
            time.sleep(settle)                 # let a multi-file save finish
            fp = _fingerprint(root)
            last = fp
            run_once(root, budget)
        time.sleep(interval)
