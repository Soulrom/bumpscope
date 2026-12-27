# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- An object whose definition moved to another module was reported as removed from every path, even
  those that still work, such as `marshmallow.EXCLUDE` in marshmallow 4. Only the paths that are
  gone are listed now, and the moved object itself is compared with the old one.

## [0.3.0] - 2026-12-23

A report for coding agents.

### Added

- `check --format agent` prints the report for a coding agent as plain text: each change once, with
  the new signature, the parameters added since the installed version, or the names added next to a
  removed object, and every place that uses it with its source line. It always lists what was not
  checked, and gives the command that checks the edited code against the same two versions. Capped
  at about 25,000 characters, saying what was left out.

## [0.2.2] - 2026-12-23

### Fixed

- With griffe 2.5, which a fresh install gets, "Base class was removed" was reported for classes
  that did not lose a base, such as `(str, Enum)` that became `(StrEnum)`, and more than once for
  a class that lost several.

## [0.2.1] - 2026-12-23

The first version on PyPI. `check` finds more of the ways code uses a package.

### Added

- `check` finds names that come from a wildcard import: `from httpx import *`, then
  `Client(proxies=...)`.
- `check` finds arguments passed through `httpx.Client.__init__(self, proxies=...)` and
  `functools.partial(httpx.Client, proxies=...)`.
- `check` follows another name given to a class or function at module level: `K = httpx.Client`,
  then `K(proxies=...)`. The name must be assigned only once.
- `check` follows subclasses in the same file: `super().__init__(proxies=...)`, and calls of a
  subclass that has no `__init__` of its own.
- bumpscope is published on PyPI: `uvx bumpscope check` runs it without cloning the repository.

### Fixed

- `diff` no longer lists paths that go through a package's import of itself, such as
  `google.cloud.storage.client.google.cloud.storage.fileio.BlobWriter`. The real path was
  always listed too.

## [0.2.0] - 2026-12-23

Every package your code imports in one run, and a Markdown report for CI. Published on GitHub
only, not on PyPI.

### Added

- `bumpscope check` with no package checks every package your code imports, in parallel, and
  prints one report. Packages are found through the code's imports, not dependency files
  (ADR 0001). A failure in one package lists it under COULD NOT CHECK and the run goes on.
  Exit code: `1` if anything is affected, otherwise `2` if anything could not be checked,
  otherwise `0`.
- `--from` and `--to` without a package are a usage error (exit code 2).
- `check --format markdown` prints the report as Markdown for CI job summaries and pull
  request comments: one table per affected package, COULD NOT CHECK expanded, NO IMPACT FOUND
  collapsed. Capped at about 60,000 characters, trimming whole rows and ending with
  "and N more". stdout is written as UTF-8, so redirecting it works with any locale.
- `check` lists project files it could not read or parse under FILES NOT ANALYZED, with the
  reason. Before, they were skipped silently. Without impacts, such files make the exit code `2`.

### Changed

- `check PACKAGE` prints the new report layout, the same as for a run over many packages:
  an update count, then the sections AFFECTS YOUR CODE (by package, then by change kind),
  COULD NOT CHECK, NO IMPACT FOUND, an up-to-date count, and the limitation note, which is
  now always printed.
- A package that cannot be compared is reported under COULD NOT CHECK with the reason and
  exit code 2, instead of as an error: a version missing on PyPI, a network failure, a broken
  wheel or a parse error. Before, anything but a missing version crashed with a traceback and
  exit code 1, which read as "impacts found".
- Progress and error messages go to stderr; the report stays on stdout, for both `diff` and
  `check`. Redirecting stdout now captures only the report.
- `check PACKAGE` no longer compares a package installed from git, a URL, a local path or as
  an editable install against PyPI, which may host an unrelated package with the same name.
  It is listed under COULD NOT CHECK as "not installed from PyPI". Passing `--from` skips
  this rule.

### Fixed

- Packages inside a namespace package, such as `google-cloud-storage` (`google.cloud.storage`)
  and `ruamel.yaml`, are now compared. Before, `diff` found no changes in them and `check`
  listed them under NO IMPACT FOUND without comparing anything.
- A package whose wheel has no Python modules, such as a stubs-only package, is listed under
  COULD NOT CHECK instead of NO IMPACT FOUND, and is an error in `diff` (exit code 2).
- A class that lists `StrEnum` instead of `str, Enum` (or `IntEnum`, `IntFlag` instead of the
  bases they include) is no longer reported as "Base class was removed": it still has them.
- `check` no longer reports an older release as an update when the installed version is newer
  than the latest stable release, for example a pre-release. The package counts as up to date.
  An older version passed with `--to` is still compared.
- `check` treats versions spelled differently as the same version (`2.0` and `2.0.0`), so the
  package counts as up to date instead of being downloaded and compared with itself.

### Known limitations

- Method calls on instances are not analyzed (`c = httpx.Client(); c.get(...)`), so `check`
  can miss impacts.
- Only breaking API changes are detected, not deprecations or behavior changes.
- Packages from private indexes are compared against PyPI.

## [0.1.0] - 2026-10-14

First release. Published on GitHub only, not on PyPI.

### Added

- `bumpscope diff PACKAGE OLD NEW` lists the breaking API changes between two versions of a
  package. Both versions are downloaded from PyPI as wheels and compared statically with
  griffe, without installing or running them.
- Changes are named by the paths users import them from (`httpx.get(proxies)`), not by where
  they are defined (`httpx._api.get`). A change to `__init__` is shown as the class call
  (`httpx.Client(proxies)`).
- `bumpscope check PACKAGE` reports the places in a project's code that the breaking changes of
  an update touch, with file and line.
  - The installed version is read from the project's `.venv`; `--from` overrides it.
  - The target version is the latest stable release on PyPI, skipping pre-releases and yanked
    releases; `--to` overrides it.
  - `--project` sets the project to check; the default is the current directory.
  - Usages are found through import bindings, including aliases and `from` imports. Each kind
    of change has its own match rule; for example, a removed parameter only counts when a call
    passes it.
  - When nothing matches, `check` says "none matched in your code", never that an update is safe.
- Exit codes for both commands: `0` nothing found, `1` changes or impacts found, `2` error.
- Domain glossary (`CONTEXT.md`) and the v0.1 design (`docs/design/check-v0.1.md`).
- Test suite that runs offline, with PyPI tests behind the `network` marker, and CI on Ubuntu
  and Windows with Python 3.12 and 3.13.

### Fixed

- Redirecting output to `NUL` on Windows (or using an old cp1252 console) no longer crashes
  with `UnicodeEncodeError`: the spinner falls back to ASCII when the console cannot encode it.

### Known limitations

- Method calls on instances are not analyzed (`c = httpx.Client(); c.get(...)`), so `check`
  can miss impacts.
- Only breaking API changes are detected, not deprecations or behavior changes.
- One package per run.

[Unreleased]: https://github.com/Soulrom/bumpscope/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/Soulrom/bumpscope/compare/v0.2.2...v0.3.0
[0.2.2]: https://github.com/Soulrom/bumpscope/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/Soulrom/bumpscope/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/Soulrom/bumpscope/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/Soulrom/bumpscope/releases/tag/v0.1.0
