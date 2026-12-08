"""The 20-repository sample, fixed before any measurement was taken.

Hand-picked and stratified, not random: that is a known limitation (see README).
Selection rule: public Python projects that use pytest, in three strata. Repos
that fail to build or need external services stay in the sample and count as
"no oracle"; they are not replaced.
"""

REPOS = [
    # stratum: library (pure computation, usually well tested)
    dict(name="click", url="https://github.com/pallets/click", stratum="library"),
    dict(name="attrs", url="https://github.com/python-attrs/attrs", stratum="library"),
    dict(name="requests", url="https://github.com/psf/requests", stratum="library"),
    dict(name="more-itertools", url="https://github.com/more-itertools/more-itertools", stratum="library"),
    dict(name="packaging", url="https://github.com/pypa/packaging", stratum="library"),
    dict(name="rich", url="https://github.com/Textualize/rich", stratum="library"),
    dict(name="marshmallow", url="https://github.com/marshmallow-code/marshmallow", stratum="library"),
    dict(name="pluggy", url="https://github.com/pytest-dev/pluggy", stratum="library"),
    # stratum: tool (CLI programs: files, subprocesses, terminals)
    dict(name="httpie", url="https://github.com/httpie/cli", stratum="tool"),
    dict(name="mkdocs", url="https://github.com/mkdocs/mkdocs", stratum="tool"),
    dict(name="cookiecutter", url="https://github.com/cookiecutter/cookiecutter", stratum="tool"),
    dict(name="pre-commit", url="https://github.com/pre-commit/pre-commit", stratum="tool"),
    dict(name="black", url="https://github.com/psf/black", stratum="tool"),
    dict(name="pipx", url="https://github.com/pypa/pipx", stratum="tool"),
    # stratum: service (web frameworks and applications: state, I/O, databases, brokers)
    dict(name="flask", url="https://github.com/pallets/flask", stratum="service"),
    dict(name="httpx", url="https://github.com/encode/httpx", stratum="service"),
    dict(name="datasette", url="https://github.com/simonw/datasette", stratum="service"),
    dict(name="celery", url="https://github.com/celery/celery", stratum="service"),
    dict(name="saleor", url="https://github.com/saleor/saleor", stratum="service"),
    dict(name="mitmproxy", url="https://github.com/mitmproxy/mitmproxy", stratum="service"),
]

BY_NAME = {r["name"]: r for r in REPOS}
