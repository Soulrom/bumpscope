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
            signature="(url)",
        )
    ]


def _diff(publish, old: str, new: str) -> list[Change]:
    publish("1.0", {"demo/__init__.py": old})
    publish("2.0", {"demo/__init__.py": new})
    return apidiff.diff("demo", "1.0", "2.0")


@pytest.mark.parametrize(
    ("old", "new", "signature", "added"),
    [
        (
            "def get(url, proxies=None): ...\n",
            "def get(url: str, *, proxy: str | None = None) -> bytes: ...\n",
            "(url: str, *, proxy: str | None = None) -> bytes",
            ("proxy: str | None = None",),
        ),
        # A class call: no `self`, no return type.
        (
            "class Client:\n    def __init__(self, proxies=None) -> None: ...\n",
            "class Client:\n    def __init__(self, proxy=None, **options) -> None: ...\n",
            "(proxy=None, **options)",
            ("proxy=None", "**options"),
        ),
        (
            "class Client:\n    def send(self, proxies=None): ...\n",
            "class Client:\n    def send(self, *args): ...\n",
            "(*args)",
            ("*args",),
        ),
        # `self` is not shown, so its `/` must not be either.
        (
            "class Client:\n    def __init__(self, /, x, proxies): ...\n",
            "class Client:\n    def __init__(self, /, x): ...\n",
            "(x)",
            (),
        ),
        (
            "class Client:\n    def __init__(self, x, /, proxies): ...\n",
            "class Client:\n    def __init__(self, x, /): ...\n",
            "(x, /)",
            (),
        ),
        ("def get(url): ...\n", "def get(url, key): ...\n", "(url, key)", ("key",)),
    ],
)
def test_new_signature_and_added_parameters(publish, old, new, signature, added):
    [change] = _diff(publish, old, new)

    assert (change.signature, change.added_parameters, change.added_names) == (signature, added, ())


def test_signature_of_a_class_that_inherits_its_init(publish):
    [change] = _diff(
        publish,
        "class Base:\n    def __init__(self, url): ...\ndef Client(url): ...\n",
        "class Base:\n    def __init__(self, url): ...\nclass Client(Base): ...\n",
    )

    assert change.kind == "Public object points to a different kind of object"
    assert change.signature == "(url)"


def test_added_parameters_when_the_definition_moved(publish):
    publish(
        "1.0",
        {
            "demo/__init__.py": "from demo._a import get\n\n__all__ = ['get']\n",
            "demo/_a.py": "def get(url, proxies=None): ...\n",
        },
    )
    publish(
        "2.0",
        {
            "demo/__init__.py": "from demo._b import get\n\n__all__ = ['get']\n",
            "demo/_b.py": "def get(url, proxy=None): ...\n",
        },
    )

    [change] = [c for c in apidiff.diff("demo", "1.0", "2.0") if c.parameter]

    assert (change.signature, change.added_parameters) == ("(url, proxy=None)", ("proxy=None",))


def test_removed_object_lists_the_public_names_added_next_to_it(publish):
    [change] = _diff(
        publish,
        "def get(): ...\ndef kept(): ...\n",
        "import os\nfrom json import dumps\n"
        "def kept(): ...\ndef send(): ...\ndef fetch(): ...\ndef _private(): ...\n",
    )

    assert change.kind == "Public object was removed"
    assert change.added_names == ("demo.fetch", "demo.send")
    assert (change.signature, change.added_parameters) == ("", ())


def test_removed_method_lists_the_names_added_to_its_class(publish):
    [change] = _diff(
        publish,
        "class Base:\n    def close(self): ...\n"
        "class Client(Base):\n    def get(self): ...\n    def close(self): ...\n",
        "class Base:\n    def close(self): ...\n"
        "class Client(Base):\n    def fetch(self): ...\n    def close(self): ...\n"
        "def other(): ...\n",
    )

    assert change.labels() == ["demo.Client.get"]
    assert change.added_names == ("demo.Client.fetch",)


def test_added_names_are_named_by_their_public_path(publish):
    publish(
        "1.0",
        {
            "demo/__init__.py": "from demo._impl import get\n\n__all__ = ['get']\n",
            "demo/_impl.py": "def get(): ...\n",
        },
    )
    publish(
        "2.0",
        {
            "demo/__init__.py": "from demo._impl import fetch, helper\n\n__all__ = ['fetch']\n",
            "demo/_impl.py": "def fetch(): ...\ndef helper(): ...\n",
        },
    )

    changes = apidiff.diff("demo", "1.0", "2.0")

    assert changes
    # `helper` is imported into `demo` but not listed in `__all__`.
    assert {change.added_names for change in changes} == {("demo.fetch",)}


MOVED_OLD = {
    "demo/__init__.py": "from demo.utils import X\n",
    "demo/utils.py": "class X:\n    def send(self): ...\n",
}
MOVED_NEW = {
    "demo/__init__.py": "from demo.constants import X\n",
    "demo/constants.py": "class X:\n    def send(self): ...\n",
    "demo/utils.py": "",
}


@pytest.mark.parametrize(
    ("new", "targets"),
    [
        pytest.param({}, [["demo.utils.X"]], id="re-export stays"),
        pytest.param(
            {"demo/utils.py": "from demo.constants import X\n"}, [], id="every path stays"
        ),
        pytest.param(
            {"demo/__init__.py": ""}, [["demo.X", "demo.utils.X"]], id="re-export is gone too"
        ),
        # Now from another package: griffe cannot follow it, but the import still works.
        pytest.param(
            {"demo/__init__.py": "from other import X\n"}, [["demo.utils.X"]], id="other package"
        ),
        # Type checkers see this one, but importing it fails.
        pytest.param(
            {
                "demo/__init__.py": "from typing import TYPE_CHECKING\n"
                "if TYPE_CHECKING:\n    from demo.constants import X\n"
            },
            [["demo.X", "demo.utils.X"]],
            id="only for type checkers",
        ),
    ],
)
def test_moved_object_is_removed_only_from_paths_that_are_gone(publish, new, targets):
    publish("1.0", MOVED_OLD)
    publish("2.0", MOVED_NEW | new)

    changes = apidiff.diff("demo", "1.0", "2.0")

    assert [change.targets() for change in changes] == targets


def test_moved_class_that_lost_a_method_reports_the_method(publish):
    publish("1.0", MOVED_OLD)
    publish("2.0", MOVED_NEW | {"demo/constants.py": "class X: ...\n"})

    targets = [change.targets() for change in apidiff.diff("demo", "1.0", "2.0")]

    assert sorted(targets) == [["demo.X.send", "demo.utils.X.send"], ["demo.utils.X"]]


def test_definition_that_still_exists_is_not_a_target(publish):
    # `demo.X` is another class now, but `demo.utils.X` is the same as before.
    exports = "\n__all__ = ['X']\n"
    publish("1.0", MOVED_OLD | {"demo/__init__.py": "from demo.utils import X\n" + exports})
    publish(
        "2.0",
        MOVED_OLD
        | {
            "demo/__init__.py": "from demo.constants import X\n" + exports,
            "demo/constants.py": "class X: ...\n",
        },
    )

    [change] = apidiff.diff("demo", "1.0", "2.0")

    assert change.targets() == ["demo.X.send"]


def test_moved_function_still_reports_a_lost_parameter(publish):
    publish(
        "1.0",
        {
            "demo/__init__.py": "from demo.a import get\n",
            "demo/a.py": "def get(url, proxies=None): ...\n",
        },
    )
    publish(
        "2.0",
        {
            "demo/__init__.py": "from demo.b import get\n",
            "demo/a.py": "",
            "demo/b.py": "def get(url): ...\n",
        },
    )

    changes = {change.kind: change for change in apidiff.diff("demo", "1.0", "2.0")}

    assert "demo.get(proxies)" in changes["Parameter was removed"].labels()
    assert changes["Public object was removed"].targets() == ["demo.a.get"]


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
