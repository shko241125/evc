"""`evc lsp`: a minimal Language Server (stdio) that publishes evc findings as diagnostics.

For editors that accept any language server (Neovim, Helix, Zed, Emacs) and for
Claude Code plugins, which can ship one. It implements only what inline
diagnostics need: initialize, didOpen/didSave, publishDiagnostics, shutdown.

On save it answers twice: at once with the sub-second checks for that file, and
again when the full check (which runs tests) is done.
"""
from __future__ import annotations

import json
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
        self.root: Path | None = None
        self.lock = threading.Lock()
        self.published: set[str] = set()
        self.generation = 0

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

    # --- diagnostics --------------------------------------------------------------------------
    def to_lsp(self, d):
        line = max(0, d.line - 1)
        msg = d.message + ("\n" + "\n".join(d.detail) if d.detail else "")
        return {"range": {"start": {"line": line, "character": 0}, "end": {"line": line, "character": 200}},
                "severity": SEVERITY[d.severity], "source": "evc", "code": f"{d.kind} {d.id}", "message": msg}

    def publish(self, diags, only_file=None):
        by_file = {}
        for d in diags:
            by_file.setdefault(d.file, []).append(self.to_lsp(d))
        files = {only_file} if only_file else (set(by_file) | self.published)
        for f in files:
            self.send({"method": "textDocument/publishDiagnostics",
                       "params": {"uri": (self.root / f).as_uri(), "diagnostics": by_file.get(f, [])}})
        if not only_file:
            self.published = set(by_file)

    def full_check(self):
        self.generation += 1
        gen = self.generation

        def work():
            try:
                report = engine.check(self.root, budget=self.budget)
            except Exception:
                return
            if gen == self.generation:          # a newer save superseded this run
                self.publish(report["_diags"])

        threading.Thread(target=work, daemon=True).start()

    def rel(self, uri):
        try:
            return str(Path(unquote(urlparse(uri).path)).resolve().relative_to(self.root.resolve()))
        except (ValueError, AttributeError):
            return None

    # --- main loop ----------------------------------------------------------------------------
    def serve(self):
        while True:
            msg = self.read()
            if msg is None:
                return
            method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
            if method == "initialize":
                start = params.get("rootUri") or ((params.get("workspaceFolders") or [{}])[0].get("uri"))
                path = unquote(urlparse(start).path) if start else "."
                self.root = repo_root(path)
                self.send({"id": mid, "result": {
                    "capabilities": {"textDocumentSync": {"openClose": True, "change": 0, "save": True}},
                    "serverInfo": {"name": "evc", "version": "0.1.0"}}})
            elif method == "initialized":
                if self.root:
                    self.full_check()
            elif method == "textDocument/didSave":
                if self.root:
                    rel = self.rel(params["textDocument"]["uri"])
                    if rel:
                        fast = engine.check_file_fast(self.root, rel)
                        if fast:
                            self.publish(fast, only_file=rel)
                    self.full_check()
            elif method == "shutdown":
                self.send({"id": mid, "result": None})
            elif method == "exit":
                return
            elif mid is not None:
                self.send({"id": mid, "error": {"code": -32601, "message": "method not found"}})


def main(budget=60.0):
    Server(budget=budget).serve()
