"""Report for coding agents: layout (v0.3 design decision 7) and size cap (decision 8)."""

import re
import shlex
from pathlib import Path

import pytest
from griffe import BreakageKind, ParameterKind
from typer.testing import CliRunner

from bumpscope.apidiff import Change, Parameter
from bumpscope.cli import app
from bumpscope.impact import Impact
from bumpscope.report import PackageResult, Report, render_agent
from bumpscope.usages import UnparsedFile, Usage

runner = CliRunner()


def _change(name: str, parameter: str = "proxies", **fields) -> Change:
    return Change(
        kind="Parameter was removed",
        public_paths=(name,),
        definition_path=name,
        parameter=Parameter(parameter, 0, ParameterKind.keyword_only),
        **fields,
    )


def _impact(change: Change, line: int, source: str = "", file: str = "app/client.py") -> Impact:
    keywords = frozenset({change.parameter.name}) if change.parameter else frozenset()
    path = change.public_paths[0]
    usage = Usage(path, Path(file), line, "call", keywords=keywords, source=source)
    return Impact(change, usage, change.labels()[0])


CLIENT = _change(
    "httpx.Client",
    signature="(*, auth=None, proxy: str | None = None)",
    added_parameters=("proxy: str | None = None",),
)
CALL = "client = httpx.Client(proxies=PROXIES)"
SDK = PackageResult("internal-sdk", "2.1.0", reason="not installed from PyPI")
RICH = PackageResult("rich", "13.7.0", "15.0.0")
CLICK = PackageResult("click", "8.1.7", "8.3.0")
LIMITATION = "Method calls on instances are not analyzed, so run the project's tests as well.\n"


def _httpx(*impacts: Impact) -> PackageResult:
    return PackageResult("httpx", "0.24.1", "0.28.0", impacts=impacts)


def test_layout_matches_the_design():
    report = Report(
        (_httpx(_impact(CLIENT, 5, CALL)), SDK, RICH, CLICK, PackageResult("ok", "1", "1")),
        unparsed=(UnparsedFile(Path("app/old.py"), "line 3: invalid syntax"),),
    )

    assert render_agent(report) == (
        "bumpscope: 1 of 4 updates affects this code, 1 file not analyzed\n"
        "\n"
        "## httpx 0.24.1 -> 0.28.0\n"
        "\n"
        "httpx.Client(proxies): parameter was removed\n"
        "  added parameters: proxy: str | None = None\n"
        "  new signature: httpx.Client(*, auth=None, proxy: str | None = None)\n"
        "  used in:\n"
        "    app/client.py:5: client = httpx.Client(proxies=PROXIES)\n"
        "\n"
        "recheck after editing: bumpscope check httpx --from 0.24.1 --to 0.28.0\n"
        "\n"
        "## Not checked\n"
        "\n"
        "internal-sdk 2.1.0: not installed from PyPI\n"
        "app/old.py: line 3: invalid syntax\n" + LIMITATION + "\n"
        "## No impact found (2)\n"
        "\n"
        "click 8.1.7 -> 8.3.0, rich 13.7.0 -> 15.0.0\n"
        "\n"
        "1 package up to date, so nothing was compared for it.\n"
    )


def test_not_checked_is_there_when_everything_was_checked():
    text = render_agent(Report((RICH,)))

    assert text.startswith("bumpscope: no impact found in 1 update\n\n## Not checked\n\nMethod")
    assert "safe" not in text


def test_a_change_used_in_several_places_is_described_once():
    # The same line twice, e.g. two calls on it, is one place to look at.
    lines = [(5, "a = 1"), (5, "a = 1"), (9, "b = 2")]
    text = render_agent(Report((_httpx(*(_impact(CLIENT, n, s) for n, s in lines)),)))

    assert text.count("httpx.Client(proxies): parameter was removed") == 1
    assert text.count("new signature:") == 1
    assert "  used in:\n    app/client.py:5: a = 1\n    app/client.py:9: b = 2\n\n" in text


def test_the_signature_is_shown_once_per_changed_object():
    app_param = _change("httpx.Client", "app", signature=CLIENT.signature)
    text = render_agent(Report((_httpx(_impact(CLIENT, 5), _impact(app_param, 5)),)))

    assert text.count("proxy: str | None = None)") == 1
    assert (
        "httpx.Client(app): parameter was removed\n"
        "  new signature: the same as for httpx.Client(proxies) above\n"
    ) in text


def test_a_removed_object_lists_at_most_ten_added_names():
    names = tuple(f"demo.new{i:02}" for i in range(13))
    gone = Change("Public object was removed", ("demo.gone",), "demo.gone", added_names=names)
    result = PackageResult("demo", "1", "2", impacts=(_impact(gone, 1),))

    text = render_agent(Report((result,)))

    assert (
        "demo.gone: public object was removed\n"
        f"  added to the same module or class: {', '.join(names[:10])}, and 3 more\n"
    ) in text


def test_text_from_a_package_or_a_file_stays_on_its_line():
    change = _change("httpx.Client", signature="(x='a\n## b')", details="1 ->\n2")
    long = "x = " + "1" * 500
    unchecked = PackageResult("demo", "1", reason="HTTPError\n## No impact found")

    text = render_agent(Report((_httpx(_impact(change, 5, long)), unchecked)))

    assert "new signature: httpx.Client(x='a ## b')\n" in text
    assert "parameter was removed (1 -> 2)\n" in text
    assert "demo 1: HTTPError ## No impact found\n" in text
    [line] = [line for line in text.splitlines() if "x = 111" in line]
    assert len(line) < 250 and line.endswith("...")


NOTE = "note: a recheck can still list this after a correct fix"


@pytest.mark.parametrize(
    ("kind", "usage", "expected"),
    [
        (BreakageKind.PARAMETER_REMOVED, {"keywords": frozenset({"p"})}, False),
        # What the call unpacks, or passes in that position now, is not known.
        (BreakageKind.PARAMETER_REMOVED, {"unpacks_kwargs": True}, True),
        (BreakageKind.PARAMETER_REMOVED, {"positional_count": 2}, True),
        (BreakageKind.PARAMETER_MOVED, {"positional_count": 1}, True),
        (BreakageKind.PARAMETER_ADDED_REQUIRED, {}, False),
        (BreakageKind.OBJECT_REMOVED, {}, False),
        (BreakageKind.OBJECT_CHANGED_KIND, {}, True),
        (BreakageKind.CLASS_REMOVED_BASE, {}, True),
    ],
)
def test_note_for_changes_that_can_still_match_after_a_fix(kind, usage, expected):
    parameter = Parameter("p", 0, ParameterKind.positional_or_keyword)
    change = Change(kind, ("demo.f",), "demo.f", parameter if "PARAMETER" in kind.name else None)
    impact = Impact(change, Usage("demo.f", Path("a.py"), 1, "call", **usage), "demo.f")

    text = render_agent(Report((PackageResult("demo", "1", "2", impacts=(impact,)),)))

    assert (NOTE in text) is expected


# Size cap


def _big(changes: int, usages: int, package: str = "big") -> PackageResult:
    impacts = [
        _impact(_change(f"{package}.f{c:03}", signature="(a, b)"), u + 1, f"f{c:03}(p={u})")
        for c in range(changes)
        for u in range(usages)
    ]
    return PackageResult(package, "1", "2", impacts=tuple(impacts))


def _no_impact(n: int) -> tuple[PackageResult, ...]:
    return tuple(PackageResult(f"package{i:04}", "1.0", "2.0") for i in range(n))


def test_small_report_is_not_cut():
    assert " more" not in render_agent(Report((_big(3, 3), *_no_impact(20))))


def test_no_impact_found_is_trimmed_first():
    text = render_agent(Report((_big(3, 3), SDK, *_no_impact(500))), limit=3_000)

    assert len(text) <= 3_000
    assert text.count("(p=") == 9
    assert "## No impact found (500)\n" in text
    assert re.search(r"package\d{4} 1\.0 -> 2\.0, and \d+ more\n", text)


def test_usages_are_trimmed_before_changes():
    text = render_agent(Report((_big(5, 100), SDK, *_no_impact(50))), limit=3_000)

    assert len(text) <= 3_000
    assert text.count("parameter was removed") == 5
    shown = [len(re.findall(rf"f{c:03}\(p=", text)) for c in range(5)]
    assert min(shown) >= 1
    hidden = [int(n) for n in re.findall(r"and (\d+) more uses", text)]
    assert sum(shown) + sum(hidden) == 500
    assert "internal-sdk 2.1.0: not installed from PyPI\n" + LIMITATION in text


def test_whole_changes_are_trimmed_from_the_end_and_no_package_disappears():
    text = render_agent(Report((_big(200, 2), _big(4, 2, "zlast"), SDK)), limit=4_000)

    assert len(text) <= 4_000
    assert "big.f000(proxies)" in text and "big.f199(proxies)" not in text
    shown = text.count("parameter was removed")
    hidden = [int(n) for n in re.findall(r"and (\d+) more changes", text)]
    assert shown + sum(hidden) == 204
    # Every affected package keeps its title and the command that lists everything.
    assert "## zlast 1 -> 2\n\n...and 4 more changes" in text
    assert text.count("the recheck command lists them all") == 2
    assert "check zlast --from 1 --to 2\n" in text
    assert "internal-sdk 2.1.0: not installed from PyPI\n" + LIMITATION in text


def test_not_checked_is_never_cut():
    unchecked = tuple(PackageResult(f"sdk{i}", "1", reason="no") for i in range(80))
    unparsed = tuple(UnparsedFile(Path(f"f{i}.py"), "bad") for i in range(80))

    text = render_agent(Report((_big(9, 9), *unchecked), unparsed), limit=500)

    assert all(f"sdk{i} 1: no\n" in text and f"f{i}.py: bad\n" in text for i in range(80))
    assert LIMITATION in text


# The command


def _recheck(text: str) -> list[str]:
    [command] = re.findall(r"^recheck after editing: bumpscope (.+)$", text, re.MULTILINE)
    return shlex.split(command)


@pytest.mark.parametrize("elsewhere", [True, False])
def test_recheck_command_fails_before_the_fix_and_passes_after_it(
    publish, make_project, monkeypatch, elsewhere
):
    publish("1.0", {"demo/__init__.py": "def get(url, proxies=None): ...\n"})
    publish("2.0", {"demo/__init__.py": "def get(url, proxy=None): ...\n"})
    code = "import demo\n\n\ndemo.get('é',  proxies=1)\n"
    root = make_project({"my app/app.py": code}, installed={"demo": "1.0"}) / "my app"
    (root.parent / ".venv").rename(root / ".venv")
    if not elsewhere:
        monkeypatch.chdir(root)
    options = ["--project", str(root)] if elsewhere else []

    first = runner.invoke(app, ["check", *options, "--format", "agent"])

    assert first.exit_code == 1
    assert "    app.py:4: demo.get('é',  proxies=1)\n" in first.stdout
    assert "  added parameters: proxy=None\n" in first.stdout
    command = _recheck(first.stdout)
    # Run from another folder, the command has to say which project it is for.
    assert ("--project" in command) is elsewhere
    assert runner.invoke(app, command).exit_code == 1

    (root / "app.py").write_text(code.replace("proxies", "proxy"), encoding="utf-8")

    assert runner.invoke(app, command).exit_code == 0


def test_no_spinner_and_exit_code_for_an_unchecked_package(publish, make_project):
    root = make_project({"app.py": "import demo\n"}, installed={"demo": "1.0"})

    result = runner.invoke(
        app, ["check", "demo", "--project", str(root), "--to", "9", "--format", "agent"]
    )

    assert (result.exit_code, result.stderr) == (2, "")
    assert result.stdout.startswith("bumpscope: 1 package could not be checked\n")
