<div align="center">

<img src="https://raw.githubusercontent.com/Soulrom/bumpscope/main/assets/banner.png" alt="bumpscope" width="100%">

**See which dependency updates actually affect your Python code, before you upgrade.**

[![CI](https://github.com/Soulrom/bumpscope/actions/workflows/ci.yml/badge.svg)](https://github.com/Soulrom/bumpscope/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/Soulrom/bumpscope/blob/main/LICENSE)
[![Python](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://github.com/Soulrom/bumpscope/blob/main/pyproject.toml)
[![Status](https://img.shields.io/badge/status-early%20development-orange.svg)](https://github.com/Soulrom/bumpscope#roadmap)

</div>

> [!WARNING]
> This project is in early development, and `check` has [known limitations](https://github.com/Soulrom/bumpscope#limitations). Follow the [roadmap](https://github.com/Soulrom/bumpscope#roadmap) for progress.

## Why

Update bots tell you a new version exists. Changelogs tell you what changed. Neither tells you whether the change touches *your* code.

So you either read every changelog, or you upgrade and hope the tests catch it.

`bumpscope` compares what a library changed with what your project actually uses, and reports only the overlap.

## What works today

Run it in your project's folder, without installing anything, with [uv](https://docs.astral.sh/uv/):

```bash
uvx bumpscope check
```

Or install it as a command, with `uv tool install bumpscope` or `pipx install bumpscope`. It needs Python 3.12 or newer, and does not have to be installed in your project's `.venv`.

### `check`: what an update breaks in your code

`bumpscope check` finds the packages your code imports, reads the versions installed in your project's `.venv`, compares each with its latest release on PyPI, and reports the places in your code that the breaking changes touch. Packages are checked in parallel.

```bash
bumpscope check                                # every imported package
bumpscope check httpx                          # one package
bumpscope check --project path/to/your/project # a project in another folder
```

Which packages are checked is decided by your imports, not by your dependency files: a package your code never imports cannot break it. Packages installed from git, a URL or a local path are not compared against PyPI and are listed under COULD NOT CHECK. See [ADR 0001](https://github.com/Soulrom/bumpscope/blob/main/docs/adr/0001-check-imported-packages.md).

Real output, for a project that calls `httpx.Client(proxies=...)`:

```text
1 update available

AFFECTS YOUR CODE (1)
  httpx 0.24.1 -> 0.28.0
    PARAMETER WAS REMOVED
      app/client.py:5  httpx.Client(proxies)

(method calls on instances are not analyzed)
```

Use `--from` and `--to` with a package name to choose its versions yourself, for example when the project has no `.venv`. When nothing matches, `check` lists the package under NO IMPACT FOUND, never says that the update is safe: see [limitations](https://github.com/Soulrom/bumpscope#limitations). A package that cannot be compared, for example because the version is missing on PyPI or the download fails, is listed under COULD NOT CHECK with the reason. Files of your project that cannot be parsed are listed under FILES NOT ANALYZED. bumpscope parses your code with the Python it runs on, so run it on a version at least as new as your project's, for example `uvx --python 3.13 bumpscope check`.

The report goes to stdout; progress and errors go to stderr, so `bumpscope check httpx > report.txt` captures only the report.

Exit codes, for scripts and CI: `0` nothing found, `1` impacts found, `2` a package or a file of your project could not be checked, or the command failed.

#### Markdown report for CI

`--format markdown` prints the report as Markdown, for a GitHub Actions job summary or a pull request comment: one table per affected package, COULD NOT CHECK expanded, NO IMPACT FOUND collapsed. It is capped at about 60,000 characters, the longest lists are trimmed first and end with "and N more".

```yaml
- run: uvx bumpscope check --format markdown >> "$GITHUB_STEP_SUMMARY"
```

The step fails when impacts are found (exit code `1`) or a package or file could not be checked (`2`). Add `continue-on-error: true` to report without failing the job.

#### Report for coding agents

`--format agent` prints the report for a coding agent, such as Claude Code, so that it works from what changed in the API and where your code uses it, not from memory:

```bash
uvx bumpscope check --format agent
```

Real output, with the signature shortened here:

```text
bumpscope: 1 of 1 update affects this code

## httpx 0.24.1 -> 0.28.0

httpx.Client(proxies): parameter was removed
  added parameters: proxy: ProxyTypes | None = None
  new signature: httpx.Client(*, auth: AuthTypes | None = None, ..., trust_env: bool = True)
  used in:
    app/client.py:5: client = httpx.Client(proxies=PROXIES)

recheck after editing: bumpscope check httpx --from 0.24.1 --to 0.28.0

## Not checked

Method calls on instances are not analyzed, so run the project's tests as well.
```

It states facts and never suggests a fix. The recheck command names both versions, because after the update a plain `check` only sees that the package is up to date. The report is capped at about 25,000 characters and says what it left out; what was not checked is always listed in full. bumpscope itself calls no model.

### `diff`: every breaking change between two versions

`bumpscope diff` shows the breaking API changes between two versions of a package. It downloads both versions from PyPI and compares them statically, without installing or running them.

```bash
bumpscope diff httpx 0.24.1 0.28.0
```

Real output, shortened:

```text
httpx 0.24.1 -> 0.28.0

PARAMETER WAS REMOVED
  httpx.Client(app)
  httpx.Client(proxies)
  httpx.get(cert)
  httpx.get(proxies)
  ...

POSITIONAL PARAMETER WAS MOVED
  httpx.create_ssl_context(cert)
  httpx.create_ssl_context(verify)

29 breaking changes
```

## Where this is going

`check` covers every package your code imports, in the terminal, as Markdown or for a coding agent. Next on the roadmap: measuring whether the agent report helps on real updates. A full run in the terminal looks like this:

```text
$ bumpscope check

14 updates available

AFFECTS YOUR CODE (1)
  httpx 0.24.1 -> 0.28.0
    PARAMETER WAS REMOVED
      src/app/client.py:31  httpx.Client(proxies)
      tests/conftest.py:12  httpx.Client(app)

COULD NOT CHECK (1)
  internal-sdk 2.1.0: not installed from PyPI

NO IMPACT FOUND (12)
  rich 13.7.0 -> 15.0.0, click 8.1.7 -> 8.3.0, ...

(method calls on instances are not analyzed)
```

The full design is in [`docs/design/check-v0.2.md`](https://github.com/Soulrom/bumpscope/blob/main/docs/design/check-v0.2.md).

## How it works

```mermaid
flowchart LR
    A[Your dependencies] --> B[New versions on PyPI]
    B --> C[API diff: old vs new]
    D[Your code] --> E[Which APIs you use]
    C --> F{Overlap}
    E --> F
    F --> G[Report]
    H[Changelog + LLM] -.optional.-> G
```

## Principles

- **Read-only.** bumpscope never edits your code or your dependency files. It reports, you decide.
- **Static analysis first.** The core works without any AI. An LLM is optional and only adds what static analysis cannot see, such as behavior changes described in a changelog.
- **Measured, not claimed.** Accuracy will be reported on real dependency update pull requests from open-source projects.

## Limitations

- **Method calls on instances are not analyzed.** bumpscope follows names you import, such as `httpx.get(...)` or `Client(...)`, but not calls on objects, such as `c = httpx.Client(); c.get(...)`. It can miss impacts, so "no impact found" never means an update is safe.
- **Some other uses are not found:**
  - other methods called through `super()`, as in `super().get(...)`;
  - calls of your own subclass of a package's class, when the subclass is defined in another file or inside a function or class;
  - arguments added when calling the result of `functools.partial(httpx.Client, ...)`;
  - a class or function under another name, as in `K = httpx.Client`, when the name is assigned more than once or inside a function or class;
  - names imported through another file of your project.
- **Only breaking API changes are detected.** Deprecations and behavior changes that keep the same signatures are not reported.
- **Packages from private indexes are compared against PyPI.** bumpscope cannot tell a package installed from a private index apart from one installed from PyPI. If PyPI has an unrelated package with the same name, the results for it are wrong. Packages installed from git, a URL or a local path are recognized and not compared.

## Roadmap

- [x] **v0.1** CLI for a single package, report in the terminal
- [x] **v0.2** Every package your code imports in one run, Markdown report ([milestone](https://github.com/Soulrom/bumpscope/milestone/1))
- [ ] **v0.3** A report for coding agents: what changed, the new signatures and where your code is affected ([design](https://github.com/Soulrom/bumpscope/blob/main/docs/design/check-v0.3.md))
- [ ] **v0.4** Accuracy measured on real update pull requests
- [ ] **v0.5** Scheduled runs and chat notifications

## Related projects

- [griffe](https://github.com/mkdocstrings/griffe) detects API changes between versions of a Python package. bumpscope builds on this idea.
- [Codeshift](https://pypi.org/project/codeshift/) rewrites your code to match a new version. bumpscope only reports.
- [BreakRank](https://github.com/breakrank-dev/BreakRank) ranks breaking changes by how much they matter across the ecosystem. bumpscope looks at one specific codebase: yours.

## Contributing

Issues and pull requests are welcome. For larger changes, please open an issue first to discuss the idea.

Before opening a pull request, run the same checks as CI:

```bash
git clone https://github.com/Soulrom/bumpscope.git
cd bumpscope
uv sync
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

Tests run offline by default. Tests that download real packages from PyPI are marked `network`. Run them with `uv run pytest -m network`.

The domain terms are defined in [`CONTEXT.md`](https://github.com/Soulrom/bumpscope/blob/main/CONTEXT.md), and the design of `check` is in [`docs/design/check-v0.2.md`](https://github.com/Soulrom/bumpscope/blob/main/docs/design/check-v0.2.md), which builds on [`check-v0.1.md`](https://github.com/Soulrom/bumpscope/blob/main/docs/design/check-v0.1.md).

## License

[MIT](https://github.com/Soulrom/bumpscope/blob/main/LICENSE)