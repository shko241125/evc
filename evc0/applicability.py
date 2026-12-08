"""Applicability measurement (the first Phase 0 gate).

Question: for recent real commits, what share of the changed units has its
changed lines actually executed by some oracle inside the budget?  Here the only
oracle is "the repo's existing tests as carriers", so this is a lower bound for
the full design (no generated inputs) and an upper bound for nothing.

Per commit with Python source changes:
  phase 1  tests picked by a cheap name/import heuristic      \\ together <= 90 s  -> snapshot "v2"
  phase 2  the whole suite with the time that is left          /
  phase 3  only if phase 2 was cut off: whole suite, <= 240 s more            -> snapshot "ext"
"""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

from .common import WORK, RESULTS, git, sh, dump, load, run_budgeted, classify, own
from .envsetup import repo_dir, venv_py
from .runner import pytest_env, coverage_cmd
from .units import commit_units

V2_BUDGET = 90
EXT_BUDGET = 240
MAX_COMMITS = 15          # recent non-merge commits looked at per repo
MAX_RUN_COMMITS = 8       # of those, at most this many with Python source changes are executed


def recent_commits(d, n):
    out = git(d, "log", "--no-merges", f"-n{n}", "--format=%H%x09%P%x09%cI%x09%s")
    res = []
    for line in out.splitlines():
        sha, parents, date, subj = (line.split("\t") + ["", "", ""])[:4]
        if parents and len(parents.split()) == 1:
            # the parent must be present in the shallow clone
            rc, _ = sh(["git", "-C", str(d), "cat-file", "-e", parents + "^{commit}"])
            if rc == 0:
                res.append(dict(sha=sha, base=parents, date=date, subject=subj))
    return res


def test_files(d):
    out = git(d, "ls-files", "*.py")
    return [f for f in out.splitlines()
            if classify(f) == "py-test" and (Path(f).name.startswith("test_") or Path(f).name.endswith("_test.py"))]


def select_tests(d, changed_src, cap=12):
    """Cheap test selection: a test file is relevant if its name or its imports mention a changed module."""
    stems = set()
    for f in changed_src:
        p = Path(f)
        s = p.parent.name if p.stem == "__init__" else p.stem
        s = s.lstrip("_")
        if len(s) >= 3:
            stems.add(s)
    if not stems:
        return []
    scored = []
    for tf in test_files(d):
        name = Path(tf).stem
        score = sum(3 for s in stems if s in name)
        if score == 0:
            try:
                text = (d / tf).read_text(errors="replace")[:20000]
            except OSError:
                continue
            for s in stems:
                if re.search(rf"^\s*(from|import)\s.*\b{re.escape(s)}\b", text, re.M):
                    score += 1
        if score:
            scored.append((-score, tf))
    return [tf for _, tf in sorted(scored)[:cap]]


def cov_snapshot(name, d, rc_path, out_json):
    sh([str(venv_py(name)), "-m", "coverage", "json", f"--rcfile={rc_path}", "-i", "-q", "-o", str(out_json)],
       cwd=d, timeout=300)
    if not Path(out_json).exists():
        return {}
    data = load(out_json)
    files = {}
    root = d.resolve()
    for f, v in data.get("files", {}).items():
        p = Path(f)
        if not p.is_absolute():
            p = d / p
        try:
            rel = str(p.resolve().relative_to(root))
        except ValueError:
            continue
        files[rel] = (set(v.get("executed_lines", [])), set(v.get("missing_lines", [])))
    return files


def summary_line(out):
    for line in reversed(out.strip().splitlines()[-15:]):
        if re.search(r"\d+ (passed|failed|error|skipped)", line) or "no tests ran" in line:
            return re.sub(r"\x1b\[[0-9;]*m", "", line).strip("= ")[:200]
    return out.strip().splitlines()[-1][:200] if out.strip() else ""


def measure_commit(name, d, c, covdir):
    rec = dict(c)
    units, opaque, skipped = commit_units(d, c["base"], c["sha"])
    rec["opaque"] = opaque
    rec["skipped"] = skipped
    probed = [u for u in units if u.probe_lines]
    rec["non_executable_units"] = len(units) - len(probed)
    rec["units"] = []
    if not probed:
        rec["ran"] = False
        return rec
    git(d, "checkout", "-f", "-q", c["sha"])
    env = pytest_env(name)
    rc_path = covdir / f"{c['sha'][:10]}.rc"
    data_file = covdir / f"{c['sha'][:10]}.coverage"
    for p in covdir.glob(f"{c['sha'][:10]}.coverage*"):
        p.unlink()
    rc_path.write_text(f"[run]\ndata_file = {data_file}\nbranch = False\n[report]\nignore_errors = True\n")
    own(covdir)
    phases = []
    t0 = time.time()
    selected = select_tests(d, sorted({u.file for u in probed}))
    appended = False
    if selected:
        rc, out, el, trunc = run_budgeted(coverage_cmd(name, rc_path) + ["-q", *selected], d, env, V2_BUDGET)
        phases.append(dict(phase="selected", n_files=len(selected), rc=rc, s=round(el, 1), truncated=trunc,
                           summary=summary_line(out)))
        appended = True
    left = V2_BUDGET - (time.time() - t0)
    full_truncated = True
    if left > 5:
        rc, out, el, trunc = run_budgeted(coverage_cmd(name, rc_path, append=appended) + ["-q"], d, env, left)
        phases.append(dict(phase="full", rc=rc, s=round(el, 1), truncated=trunc, summary=summary_line(out)))
        full_truncated = trunc
        appended = True
    cov_v2 = cov_snapshot(name, d, rc_path, covdir / f"{c['sha'][:10]}.v2.json")
    rec["v2_s"] = round(time.time() - t0, 1)
    cov_ext = cov_v2
    if full_truncated:
        rc, out, el, trunc = run_budgeted(coverage_cmd(name, rc_path, append=appended) + ["-q"], d, env, EXT_BUDGET)
        phases.append(dict(phase="full-ext", rc=rc, s=round(el, 1), truncated=trunc, summary=summary_line(out)))
        cov_ext = cov_snapshot(name, d, rc_path, covdir / f"{c['sha'][:10]}.ext.json")
    rec["phases"] = phases
    rec["ran"] = True
    for u in probed:
        e2, m2 = cov_v2.get(u.file, (set(), set()))
        e3, m3 = cov_ext.get(u.file, (set(), set()))
        rec["units"].append(dict(
            file=u.file, qualname=u.qualname, kind=u.kind, deletion_only=u.deletion_only,
            probes=sorted(u.probe_lines),
            executed_v2=bool(u.probe_lines & e2), executed_ext=bool(u.probe_lines & e3),
            file_measured=bool(e3 or m3),
        ))
    for p in covdir.glob(f"{c['sha'][:10]}.coverage*"):
        p.unlink()
    return rec


def measure_repo(name):
    d = repo_dir(name)
    envinfo = load(RESULTS / "env" / f"{name}.json")
    out = dict(name=name, stratum=envinfo.get("stratum"), env_ok=bool(envinfo.get("ok")), commits=[])
    if not (d / ".git").exists():
        out["error"] = "no clone"
        return out
    head = envinfo["head"]
    git(d, "checkout", "-f", "-q", head)
    covdir = WORK / "cov" / name
    covdir.mkdir(parents=True, exist_ok=True)
    ran = 0
    for c in recent_commits(d, MAX_COMMITS):
        try:
            if not out["env_ok"] or ran >= MAX_RUN_COMMITS:
                # Still enumerate the units; they count as "not executed" (no env) or are left out (over the cap).
                units, opaque, skipped = commit_units(d, c["base"], c["sha"])
                probed = [u for u in units if u.probe_lines]
                rec = dict(c, opaque=opaque, skipped=skipped, ran=False,
                           over_cap=bool(out["env_ok"] and probed),
                           non_executable_units=len(units) - len(probed),
                           units=[dict(file=u.file, qualname=u.qualname, kind=u.kind, deletion_only=u.deletion_only,
                                       probes=sorted(u.probe_lines), executed_v2=False, executed_ext=False,
                                       file_measured=False) for u in probed])
            else:
                rec = measure_commit(name, d, c, covdir)
                ran += 1 if rec.get("ran") else 0
        except Exception as e:
            rec = dict(c, error=repr(e)[:500], units=[], opaque=[], skipped=[], ran=False)
        out["commits"].append(rec)
        print(name, c["sha"][:8], "ran" if rec.get("ran") else "-",
              sum(u["executed_v2"] for u in rec["units"]), "/", len(rec["units"]), c["subject"][:50], flush=True)
    git(d, "checkout", "-f", "-q", head)
    return out


def main():
    for name in sys.argv[1:]:
        try:
            res = measure_repo(name)
        except Exception as e:
            res = dict(name=name, error=repr(e), commits=[])
        dump(RESULTS / "applicability" / f"{name}.json", res)


if __name__ == "__main__":
    main()
