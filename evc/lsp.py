"""`evc lsp`: a minimal Language Server (stdio) that publishes evc findings as diagnostics.

For editors that accept any language server (Neovim, Helix, Zed, Emacs) and for
Claude Code plugins, which can ship one. It implements only what inline
diagnostics need: initialize, didOpen/didSave, publishDiagnostics, shutdown.

On save it answers twice: at once with the sub-second checks for that file, and
again when the full check (which runs tests) is done. Full checks never pile
up: there is one worker, and a save during a run means "run once more after
this one", however many saves there were.
"""
from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from urllib.parse import unquote, urlparse

from . import engine
from .gitio import repo_root

SEVERITY = {"error": 1, "warning": 2, "info": 3, "hint": 4}


class Server:
    def __init__(self, rfile=None, wfile=None, budget=60.0):
        self.r = rfile or sys.stdin.buffer
        self.w = wfile or sys.stdout.buffer
        self.budget = budget
        self.root: Path | None = None          # the git root, a real path
        self.shown: Path | None = None         # the same directory, spelled the way the client spells paths
        self.lock = threading.Lock()
        self.published: set[str] = set()       # files that currently carry diagnostics from a full check
        self.fast: set[str] = set()            # files that carry diagnostics from the quick check on save
        self.state = threading.Lock()
        self.wanted = False
        self.worker: threading.Thread | None = None

    # --- JSON-RPC framing ---------------------------------------------------------------------
    def read(self):
        length = 0
        while True:
            line = self.r.readline()
            if not line:
                return None
            line = line.strip()
            if not line:
                break
            if line.lower().startswith(b"content-length:"):
                length = int(line.split(b":")[1])
        return json.loads(self.r.read(length)) if length else None

    def send(self, msg):
        body = json.dumps(dict(msg, jsonrpc="2.0"), ensure_ascii=False).encode()
        with self.lock:
            self.w.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
            self.w.flush()

    # --- paths --------------------------------------------------------------------------------
    def set_root(self, client_path: str):
        self.root = repo_root(client_path)
        if self.root is None:
            return
        self.root = self.root.resolve()
        # The client may reach the repository through a symlink, or open a subdirectory of it.
        rel = os.path.relpath(self.root, Path(client_path).resolve())
        self.shown = Path(os.path.normpath(os.path.join(client_path, rel)))

    def uri(self, rel: str) -> str:
        return (self.shown / rel).as_uri()

    def rel(self, uri):
        try:
            return str(Path(unquote(urlparse(uri).path)).resolve().relative_to(self.root))
        except (ValueError, AttributeError):
            return None

    # --- diagnostics --------------------------------------------------------------------------
    def to_lsp(self, d):
        line = max(0, d.line - 1)
        msg = d.message + ("\n" + "\n".join(d.detail) if d.detail else "")
        out = {"range": {"start": {"line": line, "character": 0}, "end": {"line": line, "character": 200}},
               "severity": SEVERITY[d.severity], "source": "evc", "code": f"{d.kind}:{d.id}", "message": msg}
        if d.related:
            out["relatedInformation"] = [
                {"location": {"uri": self.uri(r["file"]),
                              "range": {"start": {"line": r["line"] - 1, "character": 0},
                                        "end": {"line": r["line"] - 1, "character": 200}}},
                 "message": r["message"]} for r in d.related]
        return out

    def publish(self, diags, only_file=None):
        """Replace what we show. With only_file, replace that file's diagnostics and leave the rest."""
        by_file = {}
        for d in diags:
            by_file.setdefault(d.file, []).append(self.to_lsp(d))
        with self.state:
            if only_file:
                # A quick result shows at once. An empty one clears only what an earlier quick result
                # put there; findings of the last full check stay until the next full check replaces them.
                if only_file in by_file:
                    files = {only_file}
                    self.fast.add(only_file)
                elif only_file in self.fast:
                    files = {only_file}
                    self.fast.discard(only_file)
                else:
                    files = set()
            else:
                files = set(by_file) | self.published | self.fast
                self.published, self.fast = set(by_file), set()
        for f in sorted(files):
            self.send({"method": "textDocument/publishDiagnostics",
                       "params": {"uri": self.uri(f), "diagnostics": by_file.get(f, [])}})

    def request_full_check(self):
        with self.state:
            self.wanted = True
            if self.worker and self.worker.is_alive():
                return
            self.worker = threading.Thread(target=self._work, daemon=True)
            self.worker.start()

    def _work(self):
        while True:
            with self.state:
                if not self.wanted:
                    self.worker = None
                    return
                self.wanted = False
            try:
                report = engine.check(self.root, budget=self.budget)
            except Exception:
                continue
            with self.state:
                stale = self.wanted            # something was saved meanwhile: a newer run follows
            if not stale:
                self.publish(report["_diags"])

    # --- main loop ----------------------------------------------------------------------------
    def serve(self):
        while True:
            msg = self.read()
            if msg is None:
                return
            method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
            if method == "initialize":
                start = params.get("rootUri") or ((params.get("workspaceFolders") or [{}])[0].get("uri"))
                self.set_root(unquote(urlparse(start).path) if start else ".")
                self.send({"id": mid, "result": {
                    "capabilities": {"textDocumentSync": {"openClose": True, "change": 0, "save": True}},
                    "serverInfo": {"name": "evc", "version": "0.6.0"}}})
            elif method == "initialized":
                if self.root:
                    self.request_full_check()
            elif method == "textDocument/didSave":
                if self.root:
                    rel = self.rel(params["textDocument"]["uri"])
                    if rel:
                        self.publish(engine.check_file_fast(self.root, rel), only_file=rel)
                    self.request_full_check()
            elif method == "shutdown":
                self.send({"id": mid, "result": None})
            elif method == "exit":
                return
            elif mid is not None:
                self.send({"id": mid, "error": {"code": -32601, "message": "method not found"}})


def main(budget=60.0):
    Server(budget=budget).serve()
