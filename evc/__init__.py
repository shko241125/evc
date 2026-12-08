"""evc: inline evidence for code changes.

One engine (engine.check) answers, for the uncommitted change in a git
repository: does it still parse, did it weaken the tests, which pre-change tests
does it break, what behaviour did it change, and which changed code did nothing
ever execute. Thin surfaces put the answer where the work happens: a CLI, Claude
Code hooks, an editor problem matcher and a small LSP server.

No LLM is involved anywhere in this package.
"""

__version__ = "0.1.0"
