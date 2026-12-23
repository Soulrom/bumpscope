import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property
from itertools import groupby

from packaging.version import InvalidVersion, Version
from rich.console import Console
from rich.markup import escape

from bumpscope.apidiff import Change
from bumpscope.impact import Impact, can_outlive_fix
from bumpscope.usages import UnparsedFile

# Shared by all commands: 0 nothing found, 1 something found, 2 error.
EXIT_OK = 0
EXIT_FOUND = 1
EXIT_ERROR = 2

# `check` follows imported names only, so it can miss impacts. Every report says so.
LIMITATION = "method calls on instances are not analyzed"


def same_version(a: str | None, b: str | None) -> bool:
    """`2.0` and `2.0.0` are the same version. Unparsable versions compare as text."""
    if a is None or b is None:
        return a == b
    try:
        return Version(a) == Version(b)
    except InvalidVersion:
        return a == b


def is_update(installed: str, latest: str) -> bool:
    """Whether `latest` is newer. Unparsable versions count as an update when they differ."""
    try:
        return Version(latest) > Version(installed)
    except InvalidVersion:
        return latest != installed


@dataclass(frozen=True)
class PackageResult:
    """The outcome of checking one package: Impacts (maybe none), unchecked, or up to date."""

    package: str
    from_version: str | None
    to_version: str | None = None
    impacts: tuple[Impact, ...] = ()
    # Set for an Unchecked package: why it could not be compared.
    reason: str | None = None

    def __post_init__(self) -> None:
        if self.is_unchecked:
            if self.impacts:
                raise ValueError(f"{self.package}: an Unchecked package cannot have Impacts")
            return
        if self.from_version is None or self.to_version is None:
            raise ValueError(f"{self.package}: a checked package needs both versions")
        if self.impacts and self.is_up_to_date:
            raise ValueError(f"{self.package}: an up-to-date package cannot have Impacts")

    @property
    def is_unchecked(self) -> bool:
        return self.reason is not None

    @property
    def is_up_to_date(self) -> bool:
        return not self.is_unchecked and same_version(self.from_version, self.to_version)

    @property
    def is_affected(self) -> bool:
        return bool(self.impacts)


@dataclass(frozen=True)
class Report:
    results: tuple[PackageResult, ...]
    # Project files whose code was not analyzed, so Impacts in them are missed.
    unparsed: tuple[UnparsedFile, ...] = ()

    def _sorted(self, keep) -> list[PackageResult]:
        return sorted((r for r in self.results if keep(r)), key=lambda r: r.package.lower())

    @cached_property
    def affected(self) -> list[PackageResult]:
        return self._sorted(lambda r: r.is_affected)

    @cached_property
    def unchecked(self) -> list[PackageResult]:
        return self._sorted(lambda r: r.is_unchecked)

    @cached_property
    def no_impact(self) -> list[PackageResult]:
        return self._sorted(lambda r: not (r.is_affected or r.is_unchecked or r.is_up_to_date))

    @cached_property
    def up_to_date(self) -> list[PackageResult]:
        return self._sorted(lambda r: r.is_up_to_date)

    def exit_code(self) -> int:
        """1 if anything is affected; otherwise 2 if a package or a file was not checked;
        otherwise 0."""
        if self.affected:
            return EXIT_FOUND
        if self.unchecked or self.unparsed:
            return EXIT_ERROR
        return EXIT_OK


def count(n: int, noun: str) -> str:
    """`1 impact`, `2 impacts`."""
    return f"{n} {noun}{'' if n == 1 else 's'}"


def print_groups(
    console: Console,
    groups: Iterable[tuple[str, list[str]]],
    indent: int = 0,
    spaced: bool = True,
) -> None:
    """Print each group as a yellow title, then its lines indented. Lines are rich markup.

    `spaced` adds a blank line after each group.
    """
    pad = " " * indent
    for title, lines in groups:
        console.print(f"{pad}[bold yellow]{title.upper()}[/bold yellow]")
        for line in lines:
            console.print(f"{pad}  {line}")
        if spaced:
            console.print()


def _versions(result: PackageResult) -> str:
    return f"{result.package} {result.from_version} -> {result.to_version}"


def _unchecked_name(result: PackageResult) -> str:
    """The package with the versions that are known."""
    name = " ".join(filter(None, [result.package, result.from_version]))
    if result.from_version and result.to_version:
        name += f" -> {result.to_version}"
    return name


def render_text(report: Report, console: Console) -> None:
    """Print the report: affected, unchecked, files not analyzed, no impact, up-to-date count,
    limitation note."""
    updates = len(report.results) - len(report.up_to_date)
    console.print(f"{count(updates, 'update')} available\n")

    if report.affected:
        console.print(f"[bold]AFFECTS YOUR CODE ({len(report.affected)})[/bold]")
        for result in report.affected:
            console.print(f"  [bold]{escape(_versions(result))}[/bold]")
            print_groups(
                console,
                (
                    (kind, [_impact_line(i) for i in group])
                    for kind, group in groupby(result.impacts, key=lambda i: i.change.kind)
                ),
                indent=4,
                spaced=False,
            )
            console.print()

    if report.unchecked:
        console.print(f"[bold]COULD NOT CHECK ({len(report.unchecked)})[/bold]")
        for result in report.unchecked:
            console.print(f"  {escape(_unchecked_name(result))}: {escape(str(result.reason))}")
        console.print()

    if report.unparsed:
        console.print(f"[bold]FILES NOT ANALYZED ({len(report.unparsed)})[/bold]")
        for unparsed in report.unparsed:
            console.print(f"  {escape(f'{unparsed.file.as_posix()}: {unparsed.reason}')}")
        console.print()

    if report.no_impact:
        console.print(f"[bold]NO IMPACT FOUND ({len(report.no_impact)})[/bold]")
        console.print("  " + ", ".join(escape(_versions(r)) for r in report.no_impact))
        console.print()

    if report.up_to_date:
        console.print(f"{count(len(report.up_to_date), 'package')} up to date")
    console.print(f"({LIMITATION})")


def _title(report: Report, code: str = "your code") -> str:
    """The result in one line, including how many files were not analyzed."""
    title = _summary(report, code)
    if report.unparsed:
        title += f", {count(len(report.unparsed), 'file')} not analyzed"
    return title


def _summary(report: Report, code: str) -> str:
    updates = len(report.results) - len(report.up_to_date)
    if report.affected:
        verb = "affects" if len(report.affected) == 1 else "affect"
        return f"{len(report.affected)} of {count(updates, 'update')} {verb} {code}"
    if not updates:
        return "no updates available"
    # Only packages that were compared count as "no impact found".
    if not report.no_impact:
        return f"{count(len(report.unchecked), 'package')} could not be checked"
    title = f"no impact found in {count(len(report.no_impact), 'update')}"
    if report.unchecked:
        title += f", {len(report.unchecked)} could not be checked"
    return title


def _location(impact: Impact) -> str:
    return f"{impact.usage.file.as_posix()}:{impact.usage.line}"


def _impact_line(impact: Impact) -> str:
    return escape(f"{_location(impact)}  {impact.label}")


# GitHub PR comments allow about 65,000 characters; leave room for whatever wraps the report.
MARKDOWN_LIMIT = 60_000
# Files not analyzed that the Markdown report names. A project can hold hundreds, e.g. templates.
MAX_UNPARSED = 50

# Characters that mean something in GitHub Markdown, escaped in free text such as a reason.
_MARKDOWN_SPECIAL = re.compile(r"([\\`*_{}\[\]<>()#+!|~])")


def _cell(text: str) -> str:
    """Escape `|` so it does not end a table cell, even inside a code span."""
    return text.replace("|", r"\|")


def _md_text(text: str) -> str:
    """Free text, such as an exception message, as one line of literal Markdown."""
    return _MARKDOWN_SPECIAL.sub(r"\\\1", " ".join(text.split()))


def _md_range(result: PackageResult) -> str:
    """`1.0 → 2.0`, `1.0` when the target is unknown, `→ 2.0` when the installed one is."""
    if result.from_version and result.to_version:
        return f"{result.from_version} → {result.to_version}"
    if result.to_version:
        return f"→ {result.to_version}"
    return result.from_version or ""


def _md_versions(result: PackageResult) -> str:
    return f"{result.package} {_md_range(result)}".rstrip()


def _assemble(report: Report, impacts_shown: int, no_impact_shown: int) -> str:
    """The Markdown report with only the first `impacts_shown` Impact rows and the first
    `no_impact_shown` NO IMPACT FOUND packages. Everything else is always complete."""
    lines = [f"## bumpscope: {_title(report)}", ""]

    if report.affected:
        lines += ["### Affects your code", ""]
        left = impacts_shown
        for result in report.affected:
            rows = result.impacts[: max(left, 0)]
            left -= len(result.impacts)
            if not rows:
                continue
            lines += [
                f"#### {_md_versions(result)}",
                "",
                "| Location | Change | Kind |",
                "|---|---|---|",
            ]
            for i in rows:
                lines.append(
                    f"| `{_cell(_location(i))}` | `{_cell(i.label)}` | {_cell(i.change.kind)} |"
                )
            lines.append("")
        hidden = sum(len(r.impacts) for r in report.affected) - impacts_shown
        if hidden > 0:
            lines += [f"...and {count(hidden, 'more impact')}.", ""]

    if report.unchecked:
        lines += ["### Could not check", ""]
        for result in report.unchecked:
            versions = _md_range(result)
            reason = _md_text(str(result.reason))
            lines.append(f"- `{result.package}`{' ' + versions if versions else ''}: {reason}")
        lines.append("")

    if report.unparsed:
        lines += ["### Files not analyzed", ""]
        for unparsed in report.unparsed[:MAX_UNPARSED]:
            lines.append(f"- `{unparsed.file.as_posix()}`: {_md_text(unparsed.reason)}")
        hidden = len(report.unparsed) - MAX_UNPARSED
        if hidden > 0:
            lines.append(f"- ...and {count(hidden, 'more file')}")
        lines.append("")

    if report.no_impact:
        shown = [_md_versions(r) for r in report.no_impact[:no_impact_shown]]
        hidden = len(report.no_impact) - len(shown)
        if hidden:
            shown.append(f"and {hidden} more")
        summary = f"No impact found ({len(report.no_impact)})"
        lines += [
            f"<details><summary>{summary}</summary>",
            "",
            ", ".join(shown),
            "",
            "</details>",
            "",
        ]

    footer = f"{LIMITATION[0].upper()}{LIMITATION[1:]}."
    if report.up_to_date:
        footer = f"{count(len(report.up_to_date), 'package')} up to date. {footer}"
    lines.append(footer)
    return "\n".join(lines) + "\n"


def _most_that_fit(upper: int, fits) -> int:
    """The largest n in [0, upper] with fits(n), for a `fits` that only gets harder as n grows."""
    low, high = 0, upper
    while low < high:
        middle = (low + high + 1) // 2
        if fits(middle):
            low = middle
        else:
            high = middle - 1
    return low


def render_markdown(report: Report, limit: int = MARKDOWN_LIMIT) -> str:
    """The report as Markdown, for CI summaries and PR comments, at most about `limit` long.

    When it is too long, NO IMPACT FOUND is trimmed first, then Impact rows from the end, each
    ending with "and N more". The title and COULD NOT CHECK are never cut, so the report can
    still exceed `limit` when they alone do. Only whole rows and list items are dropped.
    """
    impacts = sum(len(r.impacts) for r in report.affected)
    no_impact = len(report.no_impact)
    full = _assemble(report, impacts, no_impact)
    if len(full) <= limit:
        return full

    if len(_assemble(report, impacts, 0)) <= limit:
        kept = _most_that_fit(no_impact, lambda n: len(_assemble(report, impacts, n)) <= limit)
        return _assemble(report, impacts, kept)
    kept = _most_that_fit(impacts, lambda n: len(_assemble(report, n, 0)) <= limit)
    return _assemble(report, kept, 0)


# Coding agents cut long command output, and not always visibly.
AGENT_LIMIT = 25_000
MAX_ADDED_NAMES = 10
MAX_SOURCE_LENGTH = 200


def _one_line(text: str) -> str:
    """Text from a package or an exception, which must not start a line of the report."""
    return " ".join(text.split())


def _argument(text: str) -> str:
    """A command line argument, quoted in the way that every common shell reads."""
    return f'"{text}"' if re.search(r"[^\w./:+=@~-]", text) else text


def _recheck_command(result: PackageResult, project: str | None) -> str:
    arguments = [result.package, "--from", str(result.from_version), "--to", str(result.to_version)]
    if project is not None:
        arguments += ["--project", project]
    return " ".join(["bumpscope", "check", *map(_argument, arguments)])


def _by_change(result: PackageResult) -> list[tuple[Change, list[Impact]]]:
    groups: dict[Change, list[Impact]] = {}
    for impact in result.impacts:
        groups.setdefault(impact.change, []).append(impact)
    return list(groups.items())


def _agent_change(
    change: Change, impacts: list[Impact], described: dict[tuple[str, str], str], usages_shown: int
) -> list[str]:
    """One change with its Usages. `described` maps the objects whose signature the package's
    section already shows to the change it is shown for."""
    # As the project names it: a change can have more public paths than the code uses.
    labels = ", ".join(dict.fromkeys(i.label for i in impacts))
    kind = change.kind[0].lower() + change.kind[1:]
    details = f" ({_one_line(change.details)})" if change.details else ""
    lines = [f"{labels}: {kind}{details}"]

    if change.signature:
        key = (change.definition_path, change.signature)
        if key in described:
            lines.append(f"  new signature: the same as for {described[key]} above")
        else:
            described[key] = labels
            if change.added_parameters:
                added = _one_line(", ".join(change.added_parameters))
                lines.append(f"  added parameters: {added}")
            suffix = f"({change.parameter.name})" if change.parameter else ""
            name = impacts[0].label.removesuffix(suffix)
            lines.append(f"  new signature: {name}{_one_line(change.signature)}")
    if change.added_names:
        names = list(change.added_names[:MAX_ADDED_NAMES])
        if hidden := len(change.added_names) - len(names):
            names.append(f"and {hidden} more")
        lines.append(f"  added to the same module or class: {', '.join(names)}")
    if any(map(can_outlive_fix, impacts)):
        lines.append(
            "  note: a recheck can still list this after a correct fix, because it cannot tell "
            "the fixed code from the old one"
        )

    lines.append("  used in:")
    # Two uses on one line are one place to look at.
    usages = list(dict.fromkeys((_location(i), i.usage.source) for i in impacts))
    for location, source in usages[:usages_shown]:
        if len(source) > MAX_SOURCE_LENGTH:
            source = source[:MAX_SOURCE_LENGTH] + "..."
        lines.append(f"    {location}: {source}")
    if (hidden := len(usages) - usages_shown) > 0:
        lines.append(f"    ...and {count(hidden, 'more use')}")
    return [*lines, ""]


def _assemble_agent(
    report: Report, project: str | None, changes_shown: int, usages_shown: int, no_impact_shown: int
) -> str:
    """The agent report with the first `changes_shown` changes, `usages_shown` Usages of each,
    and `no_impact_shown` NO IMPACT FOUND packages. Everything else is always complete."""
    lines = [f"bumpscope: {_title(report, 'this code')}", ""]

    left = changes_shown
    for result in report.affected:
        lines += [f"## {_versions(result)}", ""]
        changes = _by_change(result)
        described: dict[tuple[str, str], str] = {}
        cut = False
        for change, impacts in changes[:left]:
            lines += _agent_change(change, impacts, described, usages_shown)
            cut = cut or len(impacts) > usages_shown
        if (hidden := len(changes) - left) > 0:
            lines += [f"...and {count(hidden, 'more change')}", ""]
            cut = True
        left = max(left - len(changes), 0)
        if cut:
            lines.append("This list was shortened: the recheck command lists them all.")
        lines += [f"recheck after editing: {_recheck_command(result, project)}", ""]

    lines += ["## Not checked", ""]
    lines += [f"{_unchecked_name(r)}: {_one_line(str(r.reason))}" for r in report.unchecked]
    lines += [f"{u.file.as_posix()}: {_one_line(u.reason)}" for u in report.unparsed]
    limitation = f"{LIMITATION[0].upper()}{LIMITATION[1:]}"
    lines += [f"{limitation}, so run the project's tests as well.", ""]

    if report.no_impact:
        shown = [_versions(r) for r in report.no_impact[:no_impact_shown]]
        if hidden := len(report.no_impact) - len(shown):
            shown.append(f"and {hidden} more")
        lines += [f"## No impact found ({len(report.no_impact)})", "", ", ".join(shown), ""]
    if n := len(report.up_to_date):
        them = "it" if n == 1 else "them"
        lines += [f"{count(n, 'package')} up to date, so nothing was compared for {them}.", ""]
    return "\n".join(lines)


def render_agent(report: Report, project: str | None = None, limit: int = AGENT_LIMIT) -> str:
    """The report for a coding agent, as plain text of at most about `limit` characters.

    `project` is what the Recheck command needs as `--project`, or None for the current folder.
    When the report is too long, NO IMPACT FOUND is trimmed first, then the Usages of each change,
    then whole changes from the end, each ending with "and N more". "Not checked" and the name of
    every affected package are never cut, so the report can still exceed `limit`.
    """
    changes = sum(len(_by_change(r)) for r in report.affected)
    usages = max((len(i) for r in report.affected for _, i in _by_change(r)), default=0)
    no_impact = len(report.no_impact)

    def render(changes: int, usages: int, no_impact: int) -> str:
        return _assemble_agent(report, project, changes, usages, no_impact)

    def fits(*shown: int) -> bool:
        return len(render(*shown)) <= limit

    if fits(changes, usages, no_impact):
        return render(changes, usages, no_impact)
    if fits(changes, usages, 0):
        kept = _most_that_fit(no_impact, lambda n: fits(changes, usages, n))
        return render(changes, usages, kept)
    if fits(changes, 1, 0):
        return render(changes, _most_that_fit(usages, lambda n: fits(changes, n, 0)), 0)
    return render(_most_that_fit(changes, lambda n: fits(n, 1, 0)), 1, 0)
