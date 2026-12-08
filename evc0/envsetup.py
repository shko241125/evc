"""Clone a repo and build a test environment from its own declared configuration.

No per-repo recipes: the point of the measurement is what a generic tool can do
with "the existing build setup". A repo whose environment cannot be built this
way is recorded as such and counted as having no oracle.
"""
from __future__ import annotations

import re
import sys
import time
import tomllib
from pathlib import Path

from .common import WORK, RESULTS, sh, git, dump, run_budgeted, ensure_box, own
from .repos import BY_NAME

TEST_KEYS = re.compile(r"^(test|tests|testing|dev|develop|development|pytest|ci|all|typing)$", re.I)
PIP_TIMEOUT = 900


def repo_dir(name):
    return WORK / "repos" / name


def venv_py(name):
    return repo_dir(name) / ".evc-venv" / "bin" / "python"


def _group_reqs(groups: dict, key: str, seen=None):
    seen = seen or set()
    if key in seen or key not in groups:
        return []
    seen.add(key)
    out = []
    for item in groups[key]:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict) and "include-group" in item:
            out += _group_reqs(groups, item["include-group"], seen)
    return out


def declared_test_requirements(d: Path):
    """Collect test/dev requirements from pyproject extras, dependency groups and requirement files."""
    extras, reqs, files = [], [], []
    pp = d / "pyproject.toml"
    if pp.exists():
        try:
            data = tomllib.loads(pp.read_text())
        except Exception:
            data = {}
        opt = data.get("project", {}).get("optional-dependencies", {}) or {}
        extras += [k for k in opt if TEST_KEYS.match(k)]
        groups = data.get("dependency-groups", {}) or {}
        for k in groups:
            if TEST_KEYS.match(k):
                reqs += _group_reqs(groups, k)
        poetry = data.get("tool", {}).get("poetry", {})
        for gname, g in (poetry.get("group", {}) or {}).items():
            if TEST_KEYS.match(gname):
                for pkg, spec in (g.get("dependencies", {}) or {}).items():
                    reqs.append(pkg)  # version pins dropped: spike only
    sc = d / "setup.cfg"
    if sc.exists():
        import configparser
        cp = configparser.ConfigParser()
        try:
            cp.read(sc)
            if cp.has_section("options.extras_require"):
                extras += [k for k in cp.options("options.extras_require") if TEST_KEYS.match(k)]
        except Exception:
            pass
    for pat in ["requirements*test*.txt", "requirements*dev*.txt", "test*requirements*.txt", "dev*requirements*.txt",
                "requirements/*test*.txt", "requirements/*dev*.txt", "requirements/default.txt",
                "requirements/pytest.txt"]:
        files += [str(p.relative_to(d)) for p in sorted(d.glob(pat))]
    return sorted(set(extras)), reqs, sorted(set(files))


def setup(name: str, depth: int = 60) -> dict:
    spec = BY_NAME[name]
    d = repo_dir(name)
    info = dict(name=name, stratum=spec["stratum"], url=spec["url"], steps=[], ok=False)
    t0 = time.time()
    ensure_box()
    if not (d / ".git").exists():
        d.parent.mkdir(parents=True, exist_ok=True)
        # Cloning executes no repository code (a fresh clone has no hooks), so it runs outside the sandbox.
        rc, out = sh(["git", "clone", "--quiet", "--depth", str(depth), spec["url"], str(d)], timeout=900,
                     trusted=True)
        if rc != 0:
            info["error"] = "clone failed: " + out[-500:]
            return info
    own(d)
    info["head"] = git(d, "rev-parse", "HEAD").strip()
    info["head_date"] = git(d, "log", "-1", "--format=%cI").strip()
    py = venv_py(name)
    if not py.exists():
        rc, out = sh(["uv", "venv", "--quiet", "--python", sys.executable, str(d / ".evc-venv")], timeout=300,
                     net=True)
        if rc != 0:
            info["error"] = "venv failed: " + out[-500:]
            return info
    pip = ["uv", "pip", "install", "--quiet", "--python", str(py)]
    extras, reqs, files = declared_test_requirements(d)
    info.update(extras=extras, group_reqs=len(reqs), req_files=files)

    def step(label, cmd):
        try:
            rc, out = sh(cmd, cwd=d, timeout=PIP_TIMEOUT, net=True)
        except Exception as e:  # timeout
            rc, out = 1, repr(e)
        info["steps"].append(dict(step=label, rc=rc, tail=out[-600:] if rc else ""))
        return rc == 0

    base_ok = step("install -e .", pip + ["-e", "."])
    if extras:
        step("extras", pip + ["-e", f".[{','.join(extras)}]"])
    if reqs:
        step("groups", pip + reqs)
    for f in files:
        step(f"-r {f}", pip + ["-r", f])
    step("pytest+coverage", pip + ["pytest", "coverage"])
    info["install_ok"] = base_ok
    info["setup_s"] = round(time.time() - t0, 1)

    # Sanity run: does the suite collect and run at HEAD?
    from .runner import pytest_env, pytest_cmd
    env = pytest_env(name)
    rc, out, el, trunc = run_budgeted(pytest_cmd(name) + ["-q", "-x", "--co"], d, env, 240)
    m = re.search(r"(\d+) tests? collected|collected (\d+) items?", out)
    n = int(next(g for g in m.groups() if g)) if m else 0
    info["collected"] = n
    info["collect_rc"] = rc
    info["collect_tail"] = out[-800:] if n == 0 else ""
    info["ok"] = n > 0
    return info


def main():
    names = sys.argv[1:] or list(BY_NAME)
    for n in names:
        try:
            info = setup(n)
        except Exception as e:
            info = dict(name=n, ok=False, error=repr(e))
        dump(RESULTS / "env" / f"{n}.json", info)
        print(n, "ok" if info.get("ok") else "FAILED", info.get("collected"), info.get("error", ""), flush=True)


if __name__ == "__main__":
    main()
