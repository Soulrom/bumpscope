import ast
from pathlib import Path

import pytest

from bumpscope.usages import UnparsedFile, Usage, find_usages, imported_modules


def _usages(tmp_path: Path, source: str, roots: set[str] | None = None) -> list[Usage]:
    file = tmp_path / "app.py"
    file.write_text(source, encoding="utf-8")
    return find_usages([file], roots or {"httpx"}, tmp_path)


def _calls(usages: list[Usage]) -> list[tuple]:
    return [
        (u.path, u.line, u.positional_count, sorted(u.keywords)) for u in usages if u.kind == "call"
    ]


def test_import_and_call(tmp_path):
    usages = _usages(tmp_path, "import httpx\n\nhttpx.get('u', proxies=None)\n")

    assert usages == [
        Usage("httpx", Path("app.py"), 1),
        Usage("httpx.get", Path("app.py"), 3, "call", 1, frozenset({"proxies"})),
    ]


def test_module_alias(tmp_path):
    usages = _usages(tmp_path, "import httpx as h\nh.Client(app=1)\n")

    assert _calls(usages) == [("httpx.Client", 2, 0, ["app"])]


def test_from_import_with_alias(tmp_path):
    usages = _usages(tmp_path, "from httpx import Client as C\nC('a', 'b')\n")

    assert usages[0] == Usage("httpx.Client", Path("app.py"), 1)
    assert _calls(usages) == [("httpx.Client", 2, 2, [])]


def test_private_import_keeps_the_path_as_written(tmp_path):
    usages = _usages(tmp_path, "from httpx._api import get\nget('u')\n")

    assert _calls(usages) == [("httpx._api.get", 2, 1, [])]


def test_attribute_reference_without_call(tmp_path):
    usages = _usages(tmp_path, "import httpx\nhandler = httpx.Client.send\n")

    assert Usage("httpx.Client.send", Path("app.py"), 2) in usages


def test_unpacking_is_recorded(tmp_path):
    [_, call] = _usages(tmp_path, "import httpx\nhttpx.get(*args, timeout=1, **kw)\n")

    assert call.positional_count == 0
    assert call.keywords == {"timeout"}
    assert call.unpacks_args and call.unpacks_kwargs


def test_calls_inside_arguments_are_found(tmp_path):
    usages = _usages(tmp_path, "import httpx\nprint(httpx.get(httpx.URL('u')))\n")

    assert [c[0] for c in _calls(usages)] == ["httpx.get", "httpx.URL"]


def test_method_calls_on_instances_are_not_resolved(tmp_path):
    # The documented v0.1 gap: `c` is not followed back to `httpx.Client`.
    usages = _usages(tmp_path, "import httpx\nc = httpx.Client()\nc.get('u', proxies=1)\n")

    assert _calls(usages) == [("httpx.Client", 2, 0, [])]


def test_other_packages_and_relative_imports_are_ignored(tmp_path):
    source = "import os\nfrom . import httpx\nos.getcwd()\nhttpx.get('u')\n"

    assert _usages(tmp_path, source) == []


def test_files_that_do_not_parse_are_skipped_and_reported(tmp_path):
    (tmp_path / "bad.py").write_text("import httpx\nprint 'x'\n", encoding="utf-8")
    (tmp_path / "good.py").write_text("import httpx\n", encoding="utf-8")
    files = [tmp_path / "bad.py", tmp_path / "good.py"]

    unparsed: list[UnparsedFile] = []
    usages = find_usages(files, {"httpx"}, tmp_path, unparsed)

    assert usages == [Usage("httpx", Path("good.py"), 1)]
    [bad] = unparsed
    assert bad.file == Path("bad.py")
    assert bad.reason.startswith("line 2: ")

    unparsed = []
    assert [m.file for m in imported_modules(files, tmp_path, unparsed)] == [Path("good.py")]
    assert unparsed == [bad]


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        # `self` is passed by hand, so it does not count as an argument.
        ("httpx.Client.__init__(self, 1, proxies=2)", ("httpx.Client", 2, 1, ["proxies"])),
        ("httpx.Client.__init__(*args)", ("httpx.Client", 2, 0, [])),
        ("functools.partial(httpx.get, 'u', proxies=2)", ("httpx.get", 2, 1, ["proxies"])),
        ("partial(httpx.get, 'u')", ("httpx.get", 2, 1, [])),
        ("p(httpx.get)", ("httpx.get", 2, 0, [])),
        (
            "partial(httpx.Client.__init__, self, proxies=2)",
            ("httpx.Client", 2, 0, ["proxies"]),
        ),
    ],
)
def test_init_and_partial_count_as_calls(tmp_path, call, expected):
    imports = "import functools, httpx; from functools import partial, partial as p\n"

    usages = _usages(tmp_path, imports + call + "\n")

    assert _calls(usages) == [expected]
    # The function is not listed a second time as a plain reference.
    assert [u.line for u in usages] == [1, 2]


def test_partial_keeps_unpacking_and_usages_in_arguments(tmp_path):
    source = (
        "import httpx\nfrom functools import partial\npartial(httpx.get, httpx.URL('u'), **kw)\n"
    )

    [_, call, argument] = _usages(tmp_path, source)

    assert (call.path, call.unpacks_args, call.unpacks_kwargs) == ("httpx.get", False, True)
    assert argument.path == "httpx.URL"


def test_other_functions_named_partial_are_plain_calls(tmp_path):
    source = "import httpx\nfrom mine import partial\npartial(httpx.get, proxies=1)\n"

    assert _calls(_usages(tmp_path, source)) == []


@pytest.mark.parametrize(
    "source",
    [
        "K = httpx.Client\n",
        "K: type = httpx.Client\n",
        "Other = K = httpx.Client\n",
        "First = httpx.Client\nK = First\n",
        "if True:\n    K = httpx.Client\n",
        "h = httpx\nK = h.Client\n",
    ],
)
def test_module_level_alias(tmp_path, source):
    usages = _usages(tmp_path, f"import httpx\n{source}K(1, proxies=2)\n")

    assert [(path, *rest) for path, _, *rest in _calls(usages)] == [
        ("httpx.Client", 1, ["proxies"])
    ]


def test_alias_of_a_name_from_a_wildcard_import(tmp_path):
    source = "from httpx import *\nK = Client\nK()\n"

    assert _guessed(tmp_path, source) == [
        ("httpx.Client", 2, "httpx"),
        ("httpx.Client", 3, "httpx"),
    ]


@pytest.mark.parametrize(
    "source",
    [
        # Assigned twice: which one it is at the call is not known.
        "K = httpx.Client\nK = None\nK()\n",
        "K = None\ndef f():\n    global K\n    K = 1\nK()\n",
        "K = httpx.Client\ndef f():\n    global K\n    K = 1\nK()\n",
        # An instance, not another name for the class.
        "K = httpx.Client()\nK.get()\n",
        # The parameter hides the alias.
        "K = httpx.Client\ndef f(K):\n    K()\n",
        # Not at module level.
        "def f():\n    K = httpx.Client\nK()\n",
        "class A:\n    K = httpx.Client\nK()\n",
    ],
)
def test_names_that_are_not_a_module_level_alias(tmp_path, source):
    calls = _calls(_usages(tmp_path, "import httpx\n" + source))

    # Only `httpx.Client()` itself, on the line right after the import.
    assert [line for _, line, *_ in calls if line != 2] == []


def test_import_replaced_by_a_fallback_is_still_a_usage(tmp_path):
    source = "try:\n    from httpx import get\nexcept ImportError:\n    from other import get\n"

    assert _usages(tmp_path, source) == [Usage("httpx.get", Path("app.py"), 2)]


def _inits(tmp_path: Path, source: str) -> list[tuple]:
    """Arguments that reach a package's class through a subclass."""
    ast.parse(source)  # A file that does not parse has no usages, which would hide a typo here.
    usages = _usages(tmp_path, "import httpx\n" + source)
    return [
        (u.path, u.line, u.positional_count, sorted(u.keywords)) for u in usages if u.kind == "init"
    ]


INIT = "    def __init__(self):\n        "


@pytest.mark.parametrize(
    ("source", "line"),
    [
        (f"class A(httpx.Client):\n{INIT}super().__init__(1, proxies=2)\n", 4),
        (f"class A(httpx.Client):\n{INIT}super(A, self).__init__(1, proxies=2)\n", 4),
        (f"class A(Mixin, httpx.Client):\n{INIT}super().__init__(1, proxies=2)\n", 4),
        (f"class A(httpx.Client[int]):\n{INIT}super().__init__(1, proxies=2)\n", 4),
        ("class A(httpx.Client): ...\nA(1, proxies=2)\n", 3),
        ("class A(httpx.Client): ...\nclass B(A): ...\nB(1, proxies=2)\n", 4),
        (f"class A(httpx.Client): ...\nclass B(A):\n{INIT}super().__init__(1, proxies=2)\n", 5),
        ("class M: ...\nclass A(M, httpx.Client): ...\nA(1, proxies=2)\n", 4),
        ("K = httpx.Client\nclass A(K): ...\nA(1, proxies=2)\n", 4),
        ("def f():\n    A(1, proxies=2)\nclass A(httpx.Client): ...\n", 3),
        (
            "import functools\nclass A(httpx.Client): ...\nfunctools.partial(A, 1, proxies=2)\n",
            4,
        ),
    ],
)
def test_subclass_passes_arguments_to_the_packages_class(tmp_path, source, line):
    assert _inits(tmp_path, source) == [("httpx.Client", line, 1, ["proxies"])]


@pytest.mark.parametrize(
    "source",
    [
        # Its own `__init__` or `__new__` decides what the arguments mean.
        "class A(httpx.Client):\n    def __init__(self, x): ...\nA(1)\n",
        "class A(httpx.Client):\n    def __new__(cls, x): ...\nA(1)\n",
        "class A(httpx.Client):\n    def __init__(self, x): ...\nclass B(A): ...\nB(1)\n",
        "class A:\n    def __init__(self): ...\n"
        f"class B(A, httpx.Client):\n{INIT}super().__init__(1)\n",
        "import dataclasses\n@dataclasses.dataclass\nclass A(httpx.Client): ...\nA(1)\n",
        # Other classes and methods.
        f"class A(Mine):\n{INIT}super().__init__(1)\n",
        "class A(httpx.Client):\n    def get(self): super().get(1)\n",
        "class A(httpx.Client):\n"
        "    class B:\n"
        "        def __init__(self):\n"
        "            super().__init__(1)\n",
        "super().__init__(1)\n",
        # Which class `A` is, is not known.
        "class A(httpx.Client): ...\nclass A: ...\nA(1)\n",
        "class A(httpx.Client): ...\ndef f(A): A(1)\n",
    ],
)
def test_arguments_that_do_not_reach_the_packages_class(tmp_path, source):
    assert _inits(tmp_path, source) == []


def test_usage_keeps_its_source_line(tmp_path):
    # A form feed is not a line break for Python, and the file has its own encoding.
    code = "# coding: cp1251\r\nimport httpx\r\n\x0c\r\nif 1:\r\n    httpx.get('\u0457')\r\n"
    file = tmp_path / "app.py"
    file.write_bytes(code.encode("cp1251"))

    usages = find_usages([file], {"httpx"}, tmp_path)

    assert [(u.line, u.source) for u in usages] == [(2, "import httpx"), (5, "httpx.get('\u0457')")]


def _guessed(tmp_path: Path, source: str, roots: set[str] | None = None) -> list[tuple]:
    """Usages through a wildcard import: the path, the line, and the wildcard's module."""
    return [(u.path, u.line, u.wildcard) for u in _usages(tmp_path, source, roots) if u.wildcard]


def test_names_from_a_wildcard_import(tmp_path):
    source = "from httpx import *\nClient(proxies=1)\ncodes.OK\n"

    usages = _usages(tmp_path, source)

    assert usages == [
        Usage("httpx", Path("app.py"), 1),
        Usage(
            "httpx.Client", Path("app.py"), 2, "call", 0, frozenset({"proxies"}), wildcard="httpx"
        ),
        Usage("httpx.codes.OK", Path("app.py"), 3, wildcard="httpx"),
    ]


def test_a_name_can_come_from_any_wildcard_import(tmp_path):
    source = "from httpx import *\nfrom rich.console import *\nfrom other import *\nget\n"

    assert _guessed(tmp_path, source, {"httpx", "rich"}) == [
        ("httpx.get", 4, "httpx"),
        ("rich.console.get", 4, "rich.console"),
    ]


@pytest.mark.parametrize(
    "source",
    [
        "from rich import get\nget()\n",
        "from .local import get\nget()\n",
        "import get\nget()\n",
        "def get(): ...\nget()\n",
        "class get: ...\nget()\n",
        "get = 1\nget\n",
        "for get in []: get\n",
        "def f(get): return get\n",
        "def f(*get): return lambda: get\n",
        "def f():\n    get = 1\n    return get\n",
        "f = lambda get: get\n",
        "[get for get in []]\n",
        "try: ...\nexcept () as get: get\n",
        "match 1:\n    case get: get\n",
        # A wildcard import leaves out private names.
        "_get()\n",
    ],
)
def test_names_the_file_binds_do_not_come_from_a_wildcard_import(tmp_path, source):
    assert _guessed(tmp_path, "from httpx import *\n" + source) == []


def test_a_local_name_hides_the_wildcard_import_only_in_its_scope(tmp_path):
    source = "from httpx import *\ndef f(get):\n    get()\nget()\n"

    assert _guessed(tmp_path, source) == [("httpx.get", 4, "httpx")]


def _imported(tmp_path: Path, source: str) -> list[tuple[str, int, bool]]:
    file = tmp_path / "app.py"
    file.write_text(source, encoding="utf-8")
    return [(m.path, m.line, m.optional) for m in imported_modules([file], tmp_path)]


def test_imported_modules_with_their_full_paths(tmp_path):
    source = "import os\nimport google.auth as ga\nfrom google.cloud import storage, bigquery\n"

    assert _imported(tmp_path, source) == [
        ("os", 1, False),
        ("google.auth", 2, False),
        ("google.cloud.storage", 3, False),
        ("google.cloud.bigquery", 3, False),
    ]


def test_star_import_records_the_module(tmp_path):
    assert _imported(tmp_path, "from httpx import *\n") == [("httpx", 1, False)]


def test_relative_imports_are_left_out(tmp_path):
    assert _imported(tmp_path, "from . import models\nfrom .db import session\n") == []


@pytest.mark.parametrize(
    "handler", ["ImportError", "ModuleNotFoundError", "(ValueError, ImportError)"]
)
def test_imports_guarded_by_import_error_are_optional(tmp_path, handler):
    source = f"try:\n    import ujson\nexcept {handler}:\n    ujson = None\n"

    assert _imported(tmp_path, source) == [("ujson", 2, True)]


@pytest.mark.parametrize("handler", ["Exception", "BaseException", ""])
def test_broad_handlers_do_not_make_an_import_optional(tmp_path, handler):
    # Design decision 6: only ImportError and ModuleNotFoundError mark an optional dependency.
    source = f"try:\n    import internal_sdk\nexcept {handler}:\n    pass\n"

    assert _imported(tmp_path, source.replace("except :", "except:")) == [
        ("internal_sdk", 2, False)
    ]


def test_imports_in_other_try_parts_are_not_optional(tmp_path):
    source = (
        "try:\n    pass\nexcept ImportError:\n    import fallback\n"
        "try:\n    import strict\nexcept ValueError:\n    pass\n"
    )

    assert _imported(tmp_path, source) == [("fallback", 4, False), ("strict", 6, False)]


def test_nested_import_inside_a_guarded_try_is_optional(tmp_path):
    source = "try:\n    if True:\n        import ujson\nexcept ImportError:\n    pass\n"

    assert _imported(tmp_path, source) == [("ujson", 3, True)]


def test_files_that_cannot_be_read_are_skipped(tmp_path):
    # A file can vanish or be unreadable between the directory walk and the parse.
    gone = tmp_path / "gone.py"

    unparsed: list[UnparsedFile] = []
    assert imported_modules([gone], tmp_path, unparsed) == []
    assert find_usages([gone], {"httpx"}, tmp_path) == []
    assert [(u.file, u.reason) for u in unparsed] == [
        (Path("gone.py"), "No such file or directory")
    ]
