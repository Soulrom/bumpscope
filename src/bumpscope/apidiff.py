import logging
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import griffe
from griffe import Alias, Object

from bumpscope import pypi

# griffe warns about every annotation it cannot resolve. That is noise for our users.
logging.getLogger("griffe").setLevel(logging.CRITICAL)

# Changes to these names are noise: they differ in every release by design.
IGNORED_NAMES = {"__version__"}
MAX_DETAILS_LENGTH = 70
MODULE_REMOVED = "Module was removed"
# Standard enum classes that already include the bases a class had to list before.
COVERED_BASES = {
    "enum.StrEnum": {"str", "enum.Enum"},
    "enum.IntEnum": {"int", "enum.Enum"},
    "enum.IntFlag": {"int", "enum.Flag", "enum.Enum"},
}


@dataclass(frozen=True)
class Parameter:
    name: str
    # Position and kind in the old signature, or in the new one for a parameter that is new.
    index: int
    # griffe allows a parameter without a kind. Matching then treats it as neither positional
    # nor keyword, so it never counts as passed.
    kind: griffe.ParameterKind | None
    # Set only when the parameter kind was changed.
    new_kind: griffe.ParameterKind | None = None


@dataclass(frozen=True)
class Change:
    kind: str
    public_paths: tuple[str, ...]
    definition_path: str
    parameter: Parameter | None = None
    details: str = ""
    # What the API looks like in the new version. For a function, method or class call that still
    # exists: the signature without the name, as in `(url, *, proxy=None)`, and the parameters the
    # old version did not have.
    signature: str = ""
    added_parameters: tuple[str, ...] = ()
    # For a removed object: public paths that are new in the same module or class. All of them: a
    # report that shows fewer has to say how many it left out.
    added_names: tuple[str, ...] = ()

    def labels(self) -> list[str]:
        """How the change is shown: one label per public path, `__init__` as the class call."""
        suffix = f"({self.parameter.name})" if self.parameter else ""
        return [path.removesuffix(".__init__") + suffix for path in self.public_paths]

    def targets(self) -> list[str]:
        """Every path code can name the changed object by: public paths, then the definition path.

        A change to `__init__` is used through the class call, so `X.__init__` becomes `X`.
        """
        paths = dict.fromkeys([*self.public_paths, self.definition_path])
        return [path.removesuffix(".__init__") for path in paths]


def _shorten(value: Any) -> str:
    # `value` is a griffe breakage value (an expression, string, list of bases, or kind),
    # typed `Any` in griffe. All of them have a readable `str`.
    if isinstance(value, list):
        text = "[" + ", ".join(str(item) for item in value) + "]"
    else:
        text = str(value)
    text = " ".join(text.split())
    return text if len(text) <= MAX_DETAILS_LENGTH else text[: MAX_DETAILS_LENGTH - 3] + "..."


def _is_public(path: str) -> bool:
    # griffe also records wildcard imports as aliases, e.g. `httpx.httpx/_models/*`. Skip those.
    return all(
        part.isidentifier()
        and (not part.startswith("_") or (part.startswith("__") and part.endswith("__")))
        for part in path.split(".")
    )


def _paths(obj: Object | Alias) -> set[str]:
    """Every dotted path the object can be reached by: its own, re-exports, and via its parents."""
    if obj.is_alias:
        # A removed re-export: only its own path is gone, its target may still exist.
        return {obj.path}
    paths = {obj.path, *obj.aliases}
    if obj.is_module:
        # `import demo.impl` in `demo/api.py` binds `demo` there, which makes everything in the
        # package reachable as `demo.api.demo...`. Nobody imports from such a path.
        paths = {path for path in paths if not path.startswith(f"{obj.path}.")}
    parent = obj.parent
    if parent is not None:
        paths |= {f"{path}.{obj.name}" for path in _paths(parent)}
    return paths


def _public_paths(obj: Object | Alias) -> tuple[str, ...]:
    public = sorted(path for path in _paths(obj) if _is_public(path))
    return tuple(public) or (obj.path,)


def _parameter(old: object, new: object) -> Parameter | None:
    param = next((v for v in (old, new) if isinstance(v, griffe.Parameter)), None)
    if param is None:
        return None
    siblings = list(param.function.parameters) if param.function else [param]
    index = next(i for i, sibling in enumerate(siblings) if sibling is param)
    new_kind = (
        new.kind
        if isinstance(old, griffe.Parameter) and isinstance(new, griffe.Parameter)
        else None
    )
    return Parameter(
        name=param.name,
        index=index,
        kind=param.kind,
        new_kind=new_kind if new_kind is not param.kind else None,
    )


def _find(modules: griffe.ModulesCollection, path: str) -> Object | Alias | None:
    try:
        found = modules[path]
        # An alias to something outside the package only fails when it is used.
        return found.final_target if found.is_alias else found
    except (KeyError, griffe.AliasResolutionError, griffe.CyclicAliasError):
        return None


def _exists(modules: griffe.ModulesCollection, path: str) -> bool:
    """Whether code can still use the path. If unknown, yes: it is not reported as gone."""
    try:
        # An `if TYPE_CHECKING:` import is not there when the code runs.
        return bool(modules[path].runtime)
    except KeyError:
        return False
    except (griffe.AliasResolutionError, griffe.CyclicAliasError):
        # It goes through an object of another package, which is not loaded.
        return True


def _callable(obj: Object | Alias | None) -> griffe.Function | None:
    """The function that a call of the object runs: itself, or `__init__` of a class."""
    if obj is not None and obj.is_class:
        # It may be inherited, which `_find` follows.
        obj = _find(obj.modules_collection, f"{obj.path}.__init__")
    return obj if isinstance(obj, griffe.Function) else None


def _signature(function: griffe.Function) -> str:
    name = "f"
    text = function.signature(name=name, return_type=function.name != "__init__")
    text = text.removeprefix(name)
    # griffe leaves out `self`, but not the `/` of `(self, /, x)`.
    for slash, fixed in (("(/, ", "("), ("(/)", "()")):
        if text.startswith(slash):
            return fixed + text.removeprefix(slash)
    return text


def _parameter_text(parameter: griffe.Parameter) -> str:
    stars = {
        griffe.ParameterKind.var_positional: "*",
        griffe.ParameterKind.var_keyword: "**",
    }.get(parameter.kind, "")
    text = stars + parameter.name
    if parameter.annotation is not None:
        text += f": {parameter.annotation}"
    if parameter.default is not None and not stars:
        text += f"{' = ' if parameter.annotation is not None else '='}{parameter.default}"
    return text


def _added_parameters(
    function: griffe.Function, paths: Iterable[str], old_modules: griffe.ModulesCollection
) -> tuple[str, ...]:
    # Looked up by every path: the definition may have moved while a re-export stayed.
    for path in paths:
        old = _callable(_find(old_modules, path))
        if old is not None:
            names = {parameter.name for parameter in old.parameters}
            return tuple(_parameter_text(p) for p in function.parameters if p.name not in names)
    return ()


def _public_members(obj: Object | Alias) -> set[str]:
    package = obj.path.split(".", 1)[0]
    return {
        name
        for name, member in obj.all_members.items()
        if name.isidentifier()
        and not name.startswith("_")
        and (
            name in map(str, obj.exports)
            if obj.is_module and obj.exports is not None
            # `import os` in a module does not make `os` a part of the package.
            else not member.is_alias or member.target_path.split(".", 1)[0] == package
        )
    }


def _added_names(
    paths: Iterable[str],
    old_modules: griffe.ModulesCollection,
    new_modules: griffe.ModulesCollection,
) -> tuple[str, ...]:
    added: dict[str, str] = {}
    parents = {path.rpartition(".")[0] for path in paths}
    # The shortest path is the one to import from, so it names what several of them offer.
    for parent in sorted(parents, key=lambda path: (path.count("."), path)):
        old, new = _find(old_modules, parent), _find(new_modules, parent)
        if old is not None and new is not None:
            for name in _public_members(new) - _public_members(old):
                added.setdefault(name, f"{parent}.{name}")
    return tuple(sorted(added.values()))


def _lost_bases(breakage: griffe.Breakage) -> list[str]:
    """The bases a class really lost: none when `(str, Enum)` became `(StrEnum)`.

    Compared with the bases of the new class, not with `new_value`: griffe 2.5 leaves that empty
    and reports each base separately, older versions report all of the bases together.
    """
    # Canonical paths see through import aliases, and tell `enum.StrEnum` from a class of the
    # package's own with the same name. A base can also be a plain string.
    new = {getattr(base, "canonical_path", str(base)) for base in breakage.obj.bases}
    covered = new.union(*(COVERED_BASES.get(base, set()) for base in new))
    return [
        str(base)
        for base in breakage.old_value
        if getattr(base, "canonical_path", str(base)) not in covered
    ]


def _kept_paths(old: Object | Alias, new: Object | Alias) -> set[str]:
    """Public paths of objects griffe reports as removed that still work: the object moved."""
    return {
        path
        for breakage in griffe.find_breaking_changes(old, new)
        if breakage.kind is griffe.BreakageKind.OBJECT_REMOVED
        for path in _public_paths(breakage.obj)
        if _exists(new.modules_collection, path)
    }


def _explain_all(old: Object | Alias, new: Object | Alias) -> list[Change]:
    """The breaking changes between two versions of a module."""
    changes = []
    lost: dict[str, tuple[Object | Alias, list[str]]] = {}
    for breakage in griffe.find_breaking_changes(old, new):
        if breakage.kind is griffe.BreakageKind.CLASS_REMOVED_BASE:
            lost.setdefault(breakage.obj.path, (breakage.obj, []))[1].extend(_lost_bases(breakage))
        elif change := _explain(breakage, old.modules_collection, new.modules_collection):
            changes.append(change)
    # One Change per class, however many bases it lost.
    changes.extend(
        Change(
            kind=griffe.BreakageKind.CLASS_REMOVED_BASE.value,
            public_paths=_public_paths(obj),
            definition_path=obj.path,
            details=_shorten(", ".join(bases)),
        )
        for obj, bases in lost.values()
        if bases
    )
    return changes


def _explain(
    breakage: griffe.Breakage,
    old_modules: griffe.ModulesCollection,
    new_modules: griffe.ModulesCollection,
) -> Change | None:
    """The Change, or None when a removed object can still be used by all of its public paths."""
    old, new = breakage.old_value, breakage.new_value
    obj = breakage.obj
    parameter = _parameter(old, new)

    details = ""
    if parameter is None and old is not None and new is not None:
        details = f"{_shorten(old)} -> {_shorten(new)}"

    public_paths, definition_path = _public_paths(obj), obj.path
    signature, added_parameters, added_names = "", (), ()
    if breakage.kind is griffe.BreakageKind.OBJECT_REMOVED:
        public_paths = tuple(path for path in public_paths if not _exists(new_modules, path))
        if not public_paths:
            return None
        if _exists(new_modules, definition_path):
            definition_path = public_paths[0]
        added_names = _added_names(public_paths, old_modules, new_modules)
    elif function := _callable(obj):
        signature = _signature(function)
        added_parameters = _added_parameters(function, [*public_paths, obj.path], old_modules)
    return Change(
        kind=breakage.kind.value,
        public_paths=public_paths,
        definition_path=definition_path,
        parameter=parameter,
        details=details,
        signature=signature,
        added_parameters=added_parameters,
        added_names=added_names,
    )


def _load(module: str, directory: Path) -> Object | Alias:
    # allow_inspection=False: read the source only, never import or run package code.
    # resolve_aliases: record every re-export on the object, so changes get public paths.
    return griffe.load(
        module,
        search_paths=[directory],
        allow_inspection=False,
        resolve_aliases=True,
        resolve_implicit=True,
    )


def _compare(module: str, old_dir: Path, new_dir: Path) -> list[Change]:
    """The breaking changes between two versions of a module, including objects that moved.

    When `demo.utils.X` moves and `demo.X` still imports it, griffe compares `demo.X` only if it is
    in `__all__`. Without that, a parameter the moved object lost would go unnoticed, so such
    paths are marked as public.
    """
    kept = _kept_paths(_load(module, old_dir), _load(module, new_dir))
    # Loaded again: finding changes makes griffe record more paths on the objects it visits.
    old, new = _load(module, old_dir), _load(module, new_dir)
    for path in kept:
        old.modules_collection[path].public = True
    return _explain_all(old, new)


def diff(package: str, old_version: str, new_version: str) -> list[Change]:
    """Return the breaking API changes between two versions of a package."""
    with tempfile.TemporaryDirectory() as tmp:
        old_dir = pypi.download(package, old_version, Path(tmp) / "old")
        new_dir = pypi.download(package, new_version, Path(tmp) / "new")
        old_modules = pypi.wheel_modules(old_dir)
        # Without modules there is nothing to compare, which must not read as "no changes".
        for version, modules in (
            (old_version, old_modules),
            (new_version, pypi.wheel_modules(new_dir)),
        ):
            if not modules:
                raise pypi.PackageNotFoundError(
                    f"{package} {version} has no Python modules in its wheel"
                )

        changes = []
        for module in old_modules:
            # Look for the module itself, not in the list of the new wheel's modules: `google`
            # is still there when a release only drops `google/__init__.py`.
            if not pypi.has_module(new_dir, module):
                changes.append(
                    Change(kind=MODULE_REMOVED, public_paths=(module,), definition_path=module)
                )
                continue
            changes.extend(_compare(module, old_dir, new_dir))

    changes = [c for c in changes if c.definition_path.rsplit(".", 1)[-1] not in IGNORED_NAMES]
    return sorted(set(changes), key=lambda change: (change.kind, change.labels()))
