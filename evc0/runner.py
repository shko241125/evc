"""How the spike invokes a repo's test suite."""
from __future__ import annotations

import os
from functools import lru_cache

from .common import sh, PLUGIN_DIR  # noqa: F401  (PLUGIN_DIR re-exported)


@lru_cache(maxsize=None)
def installed(name):
    from .envsetup import venv_py
    rc, out = sh(["uv", "pip", "list", "--python", str(venv_py(name)), "--format", "freeze"], timeout=120)
    return {line.split("==")[0].lower().replace("_", "-") for line in out.splitlines() if "==" in line}


def pytest_env(name, extra_pythonpath=()):
    """Environment variables for a test run. Only these (plus PATH/HOME) reach the sandboxed process."""
    from .envsetup import repo_dir
    d = repo_dir(name)
    addopts = ["-p", "no:cacheprovider"]
    pk = installed(name)
    if "pytest-cov" in pk:
        addopts.append("--no-cov")
    if "pytest-xdist" in pk:
        addopts += ["-n", "0"]
    if "pytest-randomly" in pk:
        addopts += ["-p", "no:randomly"]
    pp = [str(p) for p in extra_pythonpath]
    for cand in ("src", "."):
        if (d / cand).is_dir():
            pp.append(str((d / cand).resolve()))
    return {
        "PYTEST_ADDOPTS": " ".join(addopts),
        "PYTHONHASHSEED": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
        "TZ": "UTC",
        "NO_COLOR": "1",
        "PYTHONPATH": os.pathsep.join(pp),
    }


def pytest_cmd(name):
    # --rootdir pins the directory test ids are relative to. Without it pytest derives the root
    # from the arguments, so a full run says "tests/test_a.py::t" and a run of selected tests
    # says "test_a.py::t", and recordings of the two cannot be matched.
    from .envsetup import venv_py, repo_dir
    return [str(venv_py(name)), "-m", "pytest", f"--rootdir={repo_dir(name)}"]


def coverage_cmd(name, rcfile, append=False):
    from .envsetup import venv_py
    cmd = [str(venv_py(name)), "-m", "coverage", "run", f"--rcfile={rcfile}"]
    if append:
        cmd.append("-a")
    return cmd + ["-m", "pytest"]
