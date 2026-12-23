import pytest
from griffe import ParameterKind

from bumpscope import apidiff, pypi
from bumpscope.apidiff import Change, Parameter

REEXPORTING_INIT = "from demo._impl import Client, get\n\n__all__ = ['Client', 'get']\n"


def test_removed_parameter(publish):
    publish("1.0", {"demo/__init__.py": "def get(url, proxies=None): ...\n"})
    publish("2.0", {"demo/__init__.py": "def get(url): ...\n"})

    assert apidiff.diff("demo", "1.0", "2.0") == [
        Change(
            kind="Parameter was removed",
            public_paths=("demo.get",),
            definition_path="demo.get",
            parameter=Parameter(name="proxies", index=1, kind=ParameterKind.positional_or_keyword),
        )
    ]


def test_change_is_named_by_its_public_paths(publish):
    publish(
        "1.0",
        {
            "demo/__init__.py": REEXPORTING_INIT,
            "demo/api.py": "from demo._impl import get\n\n__all__ = ['get']\n",
            "demo/_impl.py": "def get(url, proxies=None): ...\nclass Client: ...\n",
        },
    )
    publish(
        "2.0",
        {
            "demo/__init__.py": REEXPORTING_INIT,
            "demo/api.py": "from demo._impl import get\n\n__all__ = ['get']\n",
            "demo/_impl.py": "def get(url): ...\nclass Client: ...\n",
        },
    )

    [change] = apidiff.diff("demo", "1.0", "2.0")

    assert change.public_paths == ("demo.api.get", "demo.get")
    assert change.definition_path == "demo._impl.get"
    assert change.labels() == ["demo.api.get(proxies)", "demo.get(proxies)"]


@pytest.mark.parametrize(
    ("api", "labels"),
    [
        # These bind the package itself inside the package, so every object is reachable again.
        ("import demo.impl\n", ["demo.impl.get(p)"]),
        ("import demo as d\n", ["demo.impl.get(p)"]),
        # Real re-exports stay.
        ("from demo.impl import get\n", ["demo.api.get(p)", "demo.impl.get(p)"]),
        ("from demo import impl\n", ["demo.api.impl.get(p)", "demo.impl.get(p)"]),
    ],
)
def test_paths_through_an_import_of_the_package_itself_are_left_out(publish, api, labels):
    files = {"demo/__init__.py": "", "demo/api.py": api}
    publish("1.0", {**files, "demo/impl.py": "def get(u, p=None): ...\n"})
    publish("2.0", {**files, "demo/impl.py": "def get(u): ...\n"})

    [change] = apidiff.diff("demo", "1.0", "2.0")

    assert change.labels() == labels


def test_wildcard_import_is_followed_without_placeholder_paths(publish):
    init = "from demo._impl import *\n\n__all__ = ['get']\n"
    impl = "__all__ = ['get']\n\ndef get(url{params}): ...\n"
    publish("1.0", {"demo/__init__.py": init, "demo/_impl.py": impl.format(params=", cert=None")})
    publish("2.0", {"demo/__init__.py": init, "demo/_impl.py": impl.format(params="")})

    [change] = apidiff.diff("demo", "1.0", "2.0")

    assert change.public_paths == ("demo.get",)


def test_init_change_is_shown_as_class_call(publish):
    impl = "class Client:\n    def __init__(self, {params}): ...\n\ndef get(url): ...\n"
    publish(
        "1.0",
        {"demo/__init__.py": REEXPORTING_INIT, "demo/_impl.py": impl.format(params="app=None")},
    )
    publish("2.0", {"demo/__init__.py": REEXPORTING_INIT, "demo/_impl.py": impl.format(params="")})

    [change] = apidiff.diff("demo", "1.0", "2.0")

    assert change.definition_path == "demo._impl.Client.__init__"
    assert change.public_paths == ("demo.Client.__init__",)
    assert change.labels() == ["demo.Client(app)"]
    assert change.parameter == Parameter(
        name="app", index=1, kind=ParameterKind.positional_or_keyword
    )


def test_private_top_level_module_falls_back_to_definition_path(publish):
    # Like PyYAML's `_yaml`: the module is private, yet its members are still reported.
    publish("1.0", {"_demo.py": "def get(url, proxies=None): ...\n"})
    publish("2.0", {"_demo.py": "def get(url): ...\n"})

    [change] = apidiff.diff("demo", "1.0", "2.0")

    assert change.public_paths == ("_demo.get",)
    assert change.labels() == ["_demo.get(proxies)"]


def test_parameter_kind_change_keeps_old_and_new_kind(publish):
    publish("1.0", {"demo/__init__.py": "def get(url, timeout=None): ...\n"})
    publish("2.0", {"demo/__init__.py": "def get(url, *, timeout=None): ...\n"})

    [change] = apidiff.diff("demo", "1.0", "2.0")

    assert change.kind == "Parameter kind was changed"
    assert change.parameter == Parameter(
        name="timeout",
        index=1,
        kind=ParameterKind.positional_or_keyword,
        new_kind=ParameterKind.keyword_only,
    )


def test_added_required_parameter_uses_new_signature(publish):
    publish("1.0", {"demo/__init__.py": "def get(url): ...\n"})
    publish("2.0", {"demo/__init__.py": "def get(url, method): ...\n"})

    [change] = apidiff.diff("demo", "1.0", "2.0")

    assert change.kind == "Parameter was added as required"
    assert change.parameter == Parameter(
        name="method", index=1, kind=ParameterKind.positional_or_keyword
    )


def test_removed_module(publish):
    publish("1.0", {"demo/__init__.py": "", "extra.py": "X = 1\n"})
    publish("2.0", {"demo/__init__.py": ""})

    assert apidiff.diff("demo", "1.0", "2.0") == [
        Change(kind="Module was removed", public_paths=("extra",), definition_path="extra")
    ]


def test_namespace_package_is_compared(publish):
    publish("1.0", {"google/cloud/demo/__init__.py": "def get(url, proxies=None): ...\n"})
    publish("2.0", {"google/cloud/demo/__init__.py": "def get(url): ...\n"})

    [change] = apidiff.diff("google-cloud-demo", "1.0", "2.0")

    assert change.kind == "Parameter was removed"
    assert change.labels() == ["google.cloud.demo.get(proxies)"]


def test_removed_module_in_namespace_package(publish):
    publish("1.0", {"google/demo/__init__.py": "", "google/extra/__init__.py": ""})
    publish("2.0", {"google/demo/__init__.py": ""})

    assert apidiff.diff("google-demo", "1.0", "2.0") == [
        Change(
            kind="Module was removed",
            public_paths=("google.extra",),
            definition_path="google.extra",
        )
    ]


@pytest.mark.parametrize(("old_init", "new_init"), [(True, False), (False, True)])
def test_gaining_or_losing_a_namespace_init_is_not_a_removed_module(publish, old_init, new_init):
    # Older releases often ship `google/__init__.py`, newer ones use a namespace package.
    def files(has_init: bool, source: str) -> dict[str, str]:
        init = {"google/__init__.py": ""} if has_init else {}
        return {**init, "google/demo/__init__.py": source}

    publish("1.0", files(old_init, "def get(url, proxies=None): ...\n"))
    publish("2.0", files(new_init, "def get(url): ...\n"))

    changes = apidiff.diff("google-demo", "1.0", "2.0")

    assert [c.labels() for c in changes] == [["google.demo.get(proxies)"]]


@pytest.mark.parametrize("empty", ["1.0", "2.0"])
def test_wheel_without_modules_cannot_be_compared(publish, empty):
    for version in ("1.0", "2.0"):
        publish(version, {"demo-stubs/x.pyi": ""} if version == empty else {"demo.py": "X = 1\n"})

    with pytest.raises(pypi.PackageNotFoundError, match=f"demo {empty} has no Python modules"):
        apidiff.diff("demo", "1.0", "2.0")


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("from enum import Enum\nclass Kind(str, Enum): ...\n", "StrEnum"),
        ("import enum\nclass Kind(str, enum.Enum): ...\n", "StrEnum"),
        ("from enum import Enum\nclass Kind(int, Enum): ...\n", "IntEnum"),
        ("from enum import Flag\nclass Kind(int, Flag): ...\n", "IntFlag"),
    ],
)
def test_bases_merged_into_an_enum_class_are_not_removed(publish, old, new):
    publish("1.0", {"demo/__init__.py": old})
    publish("2.0", {"demo/__init__.py": f"import enum as e\nclass Kind(e.{new}): ...\n"})

    assert apidiff.diff("demo", "1.0", "2.0") == []


@pytest.mark.parametrize(
    ("old_bases", "new", "lost"),
    [
        # `StrEnum` does not cover `Mixin`.
        ("str, Mixin, Enum", "from enum import StrEnum\nclass Kind(StrEnum): ...\n", "Mixin"),
        ("str, Enum", "from enum import IntEnum\nclass Kind(IntEnum): ...\n", "str"),
        ("str, Enum", "from enum import Enum\nclass Kind(Enum): ...\n", "str"),
        # The package's own class that only shares the name.
        ("str, Enum", "class StrEnum: ...\nclass Kind(StrEnum): ...\n", "str, Enum"),
    ],
)
def test_removed_base_that_nothing_covers_is_reported(publish, old_bases, new, lost):
    mixin = "class Mixin: ...\n"
    old = f"from enum import Enum\n{mixin}class Kind({old_bases}): ...\n"
    publish("1.0", {"demo/__init__.py": old})
    publish("2.0", {"demo/__init__.py": mixin + new})

    changes = apidiff.diff("demo", "1.0", "2.0")

    # Once per class, also when it lost several bases.
    assert [(c.labels(), c.details) for c in changes if c.kind == "Base class was removed"] == [
        (["demo.Kind"], lost)
    ]


def test_version_attribute_is_ignored(publish):
    publish("1.0", {"demo/__init__.py": "__version__ = '1.0'\n"})
    publish("2.0", {"demo/__init__.py": "__version__ = '2.0'\n"})

    assert apidiff.diff("demo", "1.0", "2.0") == []


def test_no_changes(publish):
    source = {"demo/__init__.py": "def get(url): ...\n"}
    publish("1.0", source)
    publish("2.0", source)

    assert apidiff.diff("demo", "1.0", "2.0") == []


def test_changes_are_sorted_by_kind_then_label(publish):
    publish(
        "1.0",
        {"demo/__init__.py": "def b(x): ...\ndef a(x): ...\ndef gone(): ...\n"},
    )
    publish("2.0", {"demo/__init__.py": "def b(): ...\ndef a(): ...\n"})

    changes = apidiff.diff("demo", "1.0", "2.0")

    assert [c.labels() for c in changes] == [["demo.a(x)"], ["demo.b(x)"], ["demo.gone"]]


def test_targets_are_every_path_a_usage_can_name():
    change = Change(
        kind="Parameter was removed",
        public_paths=("demo.Client.__init__", "demo.api.Client.__init__"),
        definition_path="demo._client.Client.__init__",
    )

    assert change.targets() == ["demo.Client", "demo.api.Client", "demo._client.Client"]


def test_targets_are_deduplicated():
    change = Change(kind="Public object was removed", public_paths=("x",), definition_path="x")

    assert change.targets() == ["x"]
