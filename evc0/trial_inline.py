"""Replay real commits as uncommitted changes and run the MVP (`evc check`) on them.

    python3 -m evc0.trial_inline click flask ...

For each recent commit that changed Python source: check out its parent in a
scratch worktree, apply the commit's diff to the working copy without
committing, and run `evc check` twice (cold, then with the base runs cached).
That is the situation the inline tool lives in, on code we did not write.

These commits were merged by the projects' maintainers, so we treat them as
correct. Therefore:
  a block finding (regress, crash)  = a false block
  a confirm finding (pinned, ...)   = a question a human would have been asked
The repositories' code runs in the sandbox of common.py.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time

from .common import BOX_HOME, RESULTS, ROOT, SANDBOX, WORK, dump, ensure_box, git, load, own, sh
from .envsetup import repo_dir, venv_py

MAX_COMMITS = 6


def evc_pkg():
    """A copy of the evc package the sandbox user can read."""
    dst = (BOX_HOME if SANDBOX else WORK) / "evc-pkg"
    shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(ROOT / "evc", dst / "evc", ignore=shutil.ignore_patterns("__pycache__"))
    own(dst)
    return dst


def trial(name, pkg):
    d = repo_dir(name)
    app = load(RESULTS / "applicability" / f"{name}.json")
    commits = [c for c in app["commits"] if c.get("ran") and any(u["kind"] == "function" for u in c["units"])]
    out = []
    for c in commits[:MAX_COMMITS]:
        t = WORK / "trial" / f"{name}-{c['sha'][:8]}"
        git(d, "worktree", "remove", "--force", str(t), check=False)
        shutil.rmtree(t, ignore_errors=True)
        t.parent.mkdir(parents=True, exist_ok=True)
        own(t.parent)
        rec = dict(repo=name, sha=c["sha"], subject=c["subject"])
        try:
            git(d, "worktree", "add", "--detach", str(t), c["base"])
            rc, o = sh(["sh", "-c", f"git -C {t} diff --binary {c['base']} {c['sha']} | git -C {t} apply"], cwd=t)
            if rc != 0:
                raise RuntimeError("apply failed: " + o[-200:])
            # A developer's tree holds the files the build wrote (a version module, say); a fresh
            # worktree does not. Bring them over from the clone the environment was installed from.
            listed = git(d, "ls-files", "--others", "--ignored", "--exclude-standard", "--directory")
            gen = [g for g in listed.splitlines() if g.endswith((".py", ".pyi", ".so")) and not (t / g).exists()]
            for g in gen[:200]:
                sh(["sh", "-c", 'mkdir -p "$(dirname "$2")" && cp -p "$1" "$2"', "cp", str(d / g), str(t / g)], cwd=t)
            rec["generated_files"] = gen[:200]
            env = {"PYTHONPATH": str(pkg), "EVC_PYTHON": str(venv_py(name))}
            cmd = [str(venv_py(name)), "-m", "evc", "check", "--root", str(t), "--json", "--budget", "60"]
            if os.environ.get("EVC0_TRIAL_PROFILE"):                 # e.g. agent: leaks block
                cmd += ["--profile", os.environ["EVC0_TRIAL_PROFILE"]]
            runs = []
            for label in ("cold", "warm"):
                t0 = time.time()
                rc, o = sh(cmd, cwd=t, env=env, timeout=400)
                runs.append(dict(label=label, wall_s=round(time.time() - t0, 2), rc=rc))
                try:
                    report = json.loads(o[o.index("{"):])
                except ValueError:
                    raise RuntimeError("no JSON from evc: " + o[-300:])
            rec.update(runs=runs, stats=report["stats"], diagnostics=report["diagnostics"])
        except Exception as e:
            rec["error"] = repr(e)[:400]
        finally:
            git(d, "worktree", "remove", "--force", str(t), check=False)
        out.append(rec)
        kinds = {}
        for x in rec.get("diagnostics", []):
            kinds[x["kind"]] = kinds.get(x["kind"], 0) + 1
        print(name, c["sha"][:8], [r["wall_s"] for r in rec.get("runs", [])], kinds or rec.get("error", "clean"),
              "|", c["subject"][:50], flush=True)
    return out


def main():
    ensure_box()
    pkg = evc_pkg()
    for name in sys.argv[1:]:
        try:
            dump(RESULTS / os.environ.get("EVC0_TRIAL_OUT", "trial_inline") / f"{name}.json", trial(name, pkg))
        except Exception as e:
            print(name, "FAILED", repr(e)[:300], flush=True)


if __name__ == "__main__":
    main()
