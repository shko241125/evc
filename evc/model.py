"""Diagnostics: the one data structure every surface renders."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, asdict

# kind -> (severity, gate) when no policy says otherwise (evc/policy.py holds the levels)
#   gate "block":   a refutation that needs no interpretation. An agent may not end its turn on it.
#   gate "confirm": pinned behaviour changed and the pin was edited too. Only a human can say it was meant.
#   gate "inform":  evidence, shown, never blocks.
GATE_OF_LEVEL = {"advise": "inform", "restrict": "confirm", "enforce": "block"}
SEVERITY_OF_GATE = {"block": "error", "confirm": "warning", "inform": "info"}
ACTIONS = {"block": ["fix"], "confirm": ["fix", "ask_human"], "inform": ["fix", "ignore"]}
KINDS = {
    "syntax":     ("error",   "block"),    # the file does not parse
    "compile":    ("error",   "block"),    # the project's compiler or type checker rejects the change (not HEAD)
    "regress":    ("error",   "block"),    # an untouched pre-change test fails
    "crash":      ("error",   "block"),    # same recorded input: base returned, head raises; no test noticed
    "leak":       ("warning", "confirm"),  # after a pre-change test, more files, threads or processes are left than before
    "pinned":     ("warning", "confirm"),  # a pre-change test fails, and the change also edited or removed that test
    "integrity":  ("warning", "confirm"),  # the change weakens tests: removed test, fewer assertions, new skip
    "policy":     ("warning", "confirm"),  # the change loosens the rules it is judged by, or adds an exception
    "changed":    ("info",    "inform"),   # same recorded input, different result
    "growth":     ("info",    "inform"),   # after a pre-change test, more memory stays allocated than before
    "unverified": ("hint",    "inform"),   # changed code that no pre-change test executed
    "suspect":    ("info",    "inform"),   # a checker the project has not configured objects to the change
    "note":       ("hint",    "inform"),   # the check itself could not run fully
}


# What stands behind a finding. The level says what the finding does (inform, ask, block); this
# says what it is made of. Raising a level does not turn a guess into a proof.
#   tool        the language's own compiler or checker said so, and did not before the change
#   observed    a run showed it, and showed it again when the run was repeated
#   measured    counted after the same test ran twice (what was left behind)
#   structural  read from the change itself; nothing was run
#   absent      there is no evidence, and that is the finding
EVIDENCE = {"syntax": "tool", "compile": "tool", "suspect": "tool", "regress": "observed", "crash": "observed",
            "pinned": "observed", "changed": "observed", "leak": "measured", "growth": "measured",
            "integrity": "structural", "policy": "structural", "unverified": "absent", "note": ""}


@dataclass
class Diag:
    kind: str
    file: str
    line: int
    message: str
    symbol: str = ""                       # function or test the finding is about
    detail: list = field(default_factory=list)
    related: list = field(default_factory=list)   # [{file, line, message}] places worth jumping to
    at_line: bool = True                   # False: `line` is only where to show it, not the text at fault
    level: str = ""                        # advise | restrict | enforce, set by the policy; "" = the kind's default
    files: list = field(default_factory=list)     # other files the finding is about (a failing test, the changed code)
    tool_code: str = ""                    # the checking tool's own code for it (E0382, TS2322, -Wformat)
    col: int = 0                           # 1-based character columns on `line`, if the tool gave them
    end_col: int = 0
    fix: list = field(default_factory=list)       # [{file, start, end, replacement}] byte offsets; the tool's own proposal

    @property
    def severity(self):
        default_severity, default_gate = KINDS[self.kind]
        return default_severity if self.gate == default_gate else SEVERITY_OF_GATE[self.gate]

    @property
    def gate(self):
        return GATE_OF_LEVEL.get(self.level) or KINDS[self.kind][1]

    @property
    def id(self):
        """Stable across runs for the same finding, so it can be acknowledged and counted."""
        return hashlib.sha1(f"{self.kind}|{self.file}|{self.symbol}".encode()).hexdigest()[:8]

    @property
    def fingerprint(self):
        """What exactly was found. An acknowledgement covers this content, not just this place."""
        return hashlib.sha1((self.message + "|" + "|".join(map(str, self.detail))).encode()).hexdigest()[:12]

    def to_json(self):
        from .explain import CODES, advice
        level = self.level or {v: k for k, v in GATE_OF_LEVEL.items()}[self.gate]
        return dict(asdict(self), level=level, severity=self.severity, gate=self.gate, id=self.id,
                    fingerprint=self.fingerprint, code=CODES[self.kind][0], rule=self.kind,
                    help=advice(self.kind, self.gate, self.id), evidence=EVIDENCE.get(self.kind, ""),
                    # what whoever reads this may do about it; an agent follows the list, not the prose
                    actions=ACTIONS[self.gate] if self.kind != "note" else [])


def sort_key(d: Diag):
    order = {"block": 0, "confirm": 1, "inform": 2}
    return (order[d.gate], list(KINDS).index(d.kind), d.file, d.line)     # causes (syntax, compile) before effects
