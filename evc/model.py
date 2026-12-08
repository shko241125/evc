"""Diagnostics: the one data structure every surface renders."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, asdict

# kind -> (severity, gate)
#   gate "block":   a refutation that needs no interpretation. An agent may not end its turn on it.
#   gate "confirm": pinned behaviour changed and the pin was edited too. Only a human can say it was meant.
#   gate "inform":  evidence, shown, never blocks.
KINDS = {
    "syntax":     ("error",   "block"),    # the file does not parse
    "regress":    ("error",   "block"),    # an untouched pre-change test fails
    "crash":      ("error",   "block"),    # same recorded input: base returned, head raises; no test noticed
    "pinned":     ("warning", "confirm"),  # a pre-change test fails, and the change also edited or removed that test
    "integrity":  ("warning", "confirm"),  # the change weakens tests: removed test, fewer assertions, new skip
    "changed":    ("info",    "inform"),   # same recorded input, different result
    "unverified": ("hint",    "inform"),   # changed code that no pre-change test executed
    "note":       ("hint",    "inform"),   # the check itself could not run fully
}


@dataclass
class Diag:
    kind: str
    file: str
    line: int
    message: str
    symbol: str = ""                       # function or test the finding is about
    detail: list = field(default_factory=list)
    related: list = field(default_factory=list)   # [{file, line, message}] places worth jumping to

    @property
    def severity(self):
        return KINDS[self.kind][0]

    @property
    def gate(self):
        return KINDS[self.kind][1]

    @property
    def id(self):
        """Stable across runs for the same finding, so it can be acknowledged and counted."""
        return hashlib.sha1(f"{self.kind}|{self.file}|{self.symbol}".encode()).hexdigest()[:8]

    @property
    def fingerprint(self):
        """What exactly was found. An acknowledgement covers this content, not just this place."""
        return hashlib.sha1((self.message + "|" + "|".join(map(str, self.detail))).encode()).hexdigest()[:12]

    def to_json(self):
        return dict(asdict(self), severity=self.severity, gate=self.gate, id=self.id, fingerprint=self.fingerprint)


def sort_key(d: Diag):
    order = {"block": 0, "confirm": 1, "inform": 2}
    return (order[d.gate], d.file, d.line)
