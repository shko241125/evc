"""Shared helpers for the Phase 0 spike. Throwaway code: clarity over generality.

Sandbox (on by default, plan section 7.8): every command that executes code from
a measured repository runs
  - as the unprivileged user `evcbox`, which cannot read the session's files,
  - with an environment built from scratch (`env -i`), so no session variable leaks,
  - with no new privileges, and
  - for test runs, inside an empty network namespace (loopback only).
Only dependency installation gets network, and only through the session's
policy-enforcing proxy. Set EVC0_SANDBOX=0 to run directly (own fixtures only).
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = Path(os.environ.get("EVC0_RESULTS") or ROOT / "results")
SANDBOX = os.environ.get("EVC0_SANDBOX", "1") != "0"
BOX_USER = os.environ.get("EVC0_BOX_USER", "evcbox")
BOX_HOME = Path(os.environ.get("EVC0_BOX_HOME", "/var/lib/evcbox"))
WORK = Path(os.environ.get("EVC0_WORK") or (BOX_HOME / "work" if SANDBOX
                                             else "/tmp/claude-0/s/480968093847/scratchpad/evc0-work"))
PLUGIN_DIR = (BOX_HOME / "plugin") if SANDBOX else (ROOT / "evc0" / "plugin")
_HOST_ENV = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"}


def ensure_box():
    """Create the sandbox user and give it the few files it needs. Idempotent."""
    if not SANDBOX:
        WORK.mkdir(parents=True, exist_ok=True)
        return
    if subprocess.run(["id", BOX_USER], capture_output=True).returncode != 0:
        subprocess.run(["useradd", "--system", "--create-home", "--home-dir", str(BOX_HOME),
                        "--shell", "/usr/sbin/nologin", BOX_USER], check=True)
    if not Path("/usr/local/bin/uv").exists():
        shutil.copy2(shutil.which("uv"), "/usr/local/bin/uv")
    ca = os.environ.get("SSL_CERT_FILE") or "/root/.ccr/ca-bundle.crt"
    if Path(ca).exists():
        shutil.copy2(ca, BOX_HOME / "ca-bundle.crt")
    PLUGIN_DIR.mkdir(parents=True, exist_ok=True)
    for f in (ROOT / "evc0" / "plugin").glob("*.py"):
        shutil.copy2(f, PLUGIN_DIR / f.name)
    WORK.mkdir(parents=True, exist_ok=True)
    for p in (BOX_HOME, BOX_HOME / "ca-bundle.crt", PLUGIN_DIR, WORK):
        if p.exists():
            shutil.chown(p, BOX_USER, BOX_USER)
    for f in PLUGIN_DIR.glob("*.py"):
        shutil.chown(f, BOX_USER, BOX_USER)


def own(path):
    """Hand a path created by the harness to the sandbox user."""
    if SANDBOX and Path(path).exists():
        subprocess.run(["chown", "-R", f"{BOX_USER}:{BOX_USER}", str(path)], check=False, env=_HOST_ENV)


def box(cmd, env=None, net=False):
    """Wrap a command for sandboxed execution. Returns (argv, environment for the wrapper process)."""
    extra = {k: str(v) for k, v in (env or {}).items()}
    if not SANDBOX:
        return list(cmd), {**os.environ, **extra}
    base = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(BOX_HOME), "USER": BOX_USER, "LANG": "C.UTF-8"}
    if net:
        ca = str(BOX_HOME / "ca-bundle.crt")
        proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or ""
        base.update(HTTPS_PROXY=proxy, https_proxy=proxy, SSL_CERT_FILE=ca, REQUESTS_CA_BUNDLE=ca, PIP_CERT=ca)
    base.update(extra)
    argv = ["setpriv", f"--reuid={BOX_USER}", f"--regid={BOX_USER}", "--init-groups", "--no-new-privs", "--",
            "env", "-i", *[f"{k}={v}" for k, v in base.items()], *cmd]
    if not net:
        argv = ["unshare", "--net", "--", sys.executable, str(ROOT / "evc0" / "boxlaunch.py"), *argv]
    return argv, dict(_HOST_ENV)


def sh(cmd, cwd=None, env=None, timeout=600, check=False, net=False, trusted=False):
    """Run a command, return (returncode, combined output).

    trusted=True runs directly as the harness user and is only for commands that
    execute no repository code (clone, chown).
    """
    argv, penv = (list(cmd), {**os.environ, **(env or {})}) if trusted else box(cmd, env, net)
    p = subprocess.Popen(argv, cwd=cwd, env=penv, text=True, errors="replace",
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        out, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        out, _ = p.communicate()
        out = (out or "") + f"\n<timeout after {timeout}s>"
        if check:
            raise RuntimeError(f"{cmd!r} timed out")
        return 124, out
    if check and p.returncode != 0:
        raise RuntimeError(f"{cmd!r} failed ({p.returncode}):\n{out[-2000:]}")
    return p.returncode, out


def run_budgeted(cmd, cwd, env, budget_s):
    """Run a test command (sandboxed, no network) with a wall-clock budget.

    On expiry send SIGINT (pytest and coverage both shut down cleanly on it and
    write their data), then SIGKILL the process group after a grace period.
    Returns (returncode | None, output, elapsed_s, truncated).
    """
    argv, penv = box(cmd, env, net=False)
    t0 = time.time()
    p = subprocess.Popen(argv, cwd=cwd, env=penv, text=True, errors="replace",
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    truncated = False
    try:
        out, _ = p.communicate(timeout=max(1.0, budget_s))
    except subprocess.TimeoutExpired:
        truncated = True
        try:
            os.killpg(p.pid, signal.SIGINT)
        except ProcessLookupError:
            pass
        try:
            out, _ = p.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            out, _ = p.communicate()
    return p.returncode, out or "", time.time() - t0, truncated


def git(repo, *args, check=True, timeout=300):
    """git inside a measured repository: sandboxed, because tests could have planted hooks."""
    rc, out = sh(["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", *args], timeout=timeout)
    if check and rc != 0:
        raise RuntimeError(f"git {' '.join(args)} failed:\n{out[-1500:]}")
    return out


def dump(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=1, ensure_ascii=False))


def load(path):
    return json.loads(Path(path).read_text())


TEST_DIR_PARTS = {"tests", "test", "testing", "t", "testsuite"}


def classify(path: str) -> str:
    """Classify a changed file. The categories decide which denominator it joins."""
    p = Path(path)
    parts = [x.lower() for x in p.parts]
    name = p.name.lower()
    suf = p.suffix.lower()
    if suf == ".py" or suf == ".pyi":
        if (set(parts[:-1]) & TEST_DIR_PARTS or name.startswith("test_")
                or name.endswith("_test.py") or name == "conftest.py"):
            return "py-test"
        if parts[0] in {"docs", "doc", "examples", "example", "benchmarks", "bench", "scripts", "tools", "tasks"} \
                or name in {"setup.py", "noxfile.py", "tasks.py", "conf.py"}:
            return "py-aux"
        if suf == ".pyi":
            return "py-aux"
        return "py-src"
    if parts[0] in {".github", ".circleci", ".gitlab"} or name in {
            ".pre-commit-config.yaml", "tox.ini", "noxfile.py", ".gitignore", ".gitattributes",
            "codecov.yml", ".codecov.yml", ".readthedocs.yaml", ".readthedocs.yml", "makefile",
            "justfile", ".editorconfig", "renovate.json", "dependabot.yml"}:
        return "ci"
    if suf in {".md", ".rst", ".txt", ".adoc"} and "requirements" not in name and not set(parts[:-1]) & TEST_DIR_PARTS:
        return "doc"
    if parts[0] in {"docs", "doc", "changes", "changelog.d", "news", "newsfragments"}:
        return "doc"
    if name in {"pyproject.toml", "setup.cfg", "uv.lock", "poetry.lock", "pdm.lock", "package-lock.json",
                "package.json", "manifest.in", "license", "dockerfile"} or "requirements" in name:
        return "build"
    if set(parts[:-1]) & TEST_DIR_PARTS:
        return "test-data"
    if suf in {".js", ".ts", ".tsx", ".jsx", ".css", ".scss", ".html", ".jinja", ".j2", ".sql", ".graphql",
               ".c", ".h", ".pyx", ".rs", ".go", ".sh"}:
        return "other-code"
    if suf in {".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".po", ".mo", ".xml", ".csv"}:
        return "data-config"
    return "other"
