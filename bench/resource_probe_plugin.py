"""Probe: per-test resource balance (open files, threads, child processes, memory) recorded by a pytest plugin."""
import gc, json, os, threading, tracemalloc
import pytest

OUT = os.environ["RES_OUT"]
rows = []

def snapshot():
    gc.collect()
    fds = set(os.listdir("/proc/self/fd"))
    kids = open(f"/proc/self/task/{os.getpid()}/children").read().split()
    return dict(fds=len(fds), threads=threading.active_count(), children=len(kids), mem=tracemalloc.get_traced_memory()[0])

def pytest_configure(config):
    tracemalloc.start(1)

@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    before = snapshot()
    yield
    after = snapshot()
    rows.append(dict(t=item.nodeid, **{k: after[k] - before[k] for k in before}))

def pytest_unconfigure(config):
    json.dump(rows, open(OUT, "w"))
