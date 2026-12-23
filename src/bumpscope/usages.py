import ast
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from importlib.util import decode_source
from pathlib import Path


@dataclass(frozen=True)
class Usage:
    # Full dotted path the code refers to, resolved through its imports, e.g. `httpx.Client`.
    path: str
    file: Path
    line: int
    # "call" when the reference is called right there. "init" when a subclass in the project passes
    # the arguments on: `super().__init__(...)`, or a call of a subclass without its own
    # `__init__`. Otherwise "reference".
    kind: str = "reference"
    positional_count: int = 0
    keywords: frozenset[str] = field(default_factory=frozenset)
    # `f(*args)` or `f(**kwargs)`: the call might pass any parameter.
    unpacks_args: bool = False
    unpacks_kwargs: bool = False
    # Set when the name may come from `from <wildcard> import *`. That is a guess: which names
    # the import brings in is not known here, so only a change to that very name confirms it.
    wildcard: str | None = None
    # The text of that line, without indentation, for reports.
    source: str = field(default="", compare=False)


@dataclass(frozen=True)
class UnparsedFile:
    """A project file that could not be read or parsed, so its code was not analyzed."""

    file: Path
    reason: str


def _bindings(tree: ast.Module) -> dict[str, str]:
    """Map each name an absolute import binds to the dotted path it stands for.

    Scopes are not tracked: an import inside a function counts for the whole file.
    """
    bindings = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    bindings[alias.asname] = alias.name
                else:
                    # `import a.b` binds `a`.
                    root = alias.name.split(".", 1)[0]
                    bindings[root] = root
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            for alias in node.names:
                if alias.name != "*":
                    bindings[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return bindings


def _imported_names(node: ast.AST) -> list[str]:
    """The modules an absolute import statement names. Empty for any other node."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
        return [node.module]
    return []


_Function = ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda
_Comprehension = ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp
_Scope = _Function | ast.ClassDef | _Comprehension


def _scope_nodes(scope: ast.Module | _Scope) -> Iterator[ast.AST]:
    """The nodes of a scope in source order. Nested scopes are included, but not entered."""
    nodes = [scope]
    while nodes:
        node = nodes.pop()
        if node is not scope:
            yield node
        if node is scope or not isinstance(node, _Scope):
            nodes.extend(reversed(list(ast.iter_child_nodes(node))))


def _bound_names(scope: ast.Module | _Scope) -> Counter[str]:
    """How many times each name is bound directly in a scope: by assignments, parameters,
    imports and definitions."""
    names: Counter[str] = Counter()
    for node in _scope_nodes(scope):
        match node:
            case ast.Name(id=name, ctx=ast.Store()) | ast.arg(arg=name):
                names[name] += 1
            case ast.alias(name=name, asname=asname):
                names[asname or name.split(".", 1)[0]] += 1
            case (
                ast.FunctionDef(name=name)
                | ast.AsyncFunctionDef(name=name)
                | ast.ClassDef(name=name)
            ):
                names[name] += 1
            case (
                ast.ExceptHandler(name=str(name))
                | ast.MatchAs(name=str(name))
                | ast.MatchStar(name=str(name))
                | ast.MatchMapping(rest=str(name))
            ):
                names[name] += 1
    return names


# Class decorators that write an `__init__`: dataclasses and attrs.
_INIT_DECORATORS = {"dataclass", "define", "frozen", "attrs", "s"}


def _has_own_init(node: ast.ClassDef) -> bool:
    names = _bound_names(node)
    if "__init__" in names or "__new__" in names:
        return True
    for decorator in node.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", None)
        if name in _INIT_DECORATORS:
            return True
    return False


class _Visitor(ast.NodeVisitor):
    def __init__(self, file: Path, tree: ast.Module, roots: set[str]) -> None:
        self.file = file
        self.bindings = _bindings(tree)
        self.roots = roots
        self.usages: list[Usage] = []
        # Modules of the wanted `from module import *`, in order and without repeats.
        self.wildcards = list(
            dict.fromkeys(
                node.module
                for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom)
                and node.level == 0
                and node.module
                and self._wanted(node.module)
                and any(alias.name == "*" for alias in node.names)
            )
        )
        # Every Usage starts from an import, so most files need no further look. Not judged by
        # `bindings`: a fallback import of the same name replaces the first one there.
        self.has_usages = any(
            self._wanted(name) for node in ast.walk(tree) for name in _imported_names(node)
        )
        # Names bound in the scopes around the current node, the module first.
        self.scopes: list[Counter[str]] = []
        # Other names for a wanted path: `K = httpx.Client`.
        self.aliases: dict[str, list[tuple[str, str | None]]] = {}
        # The project's own module-level classes: the package's class whose `__init__` a call of
        # the class reaches, or None when the class has its own `__init__`.
        self.classes: dict[str, list[tuple[str, str | None]] | None] = {}
        # For each class around the current node: its name, and what `super().__init__` reaches.
        self.supers: list[tuple[str, list[tuple[str, str | None]]]] = []
        if self.has_usages:
            self.rebound = {
                name
                for node in ast.walk(tree)
                if isinstance(node, ast.Global)
                for name in node.names
            }
            self.scopes.append(_bound_names(tree))
            self._find_aliases(tree)
            for node in _scope_nodes(tree):
                if isinstance(node, ast.ClassDef) and self._bound_once(node.name):
                    own = _has_own_init(node)
                    self.classes[node.name] = None if own else self._inherited_init(node)

    def _bound_once(self, name: str) -> bool:
        """Whether a module-level name keeps one value: else a use of it could mean any of them."""
        return self.scopes[0][name] == 1 and name not in self.rebound

    def _inherited_init(self, node: ast.ClassDef) -> list[tuple[str, str | None]]:
        """The package's class whose `__init__` the class inherits, as far as this file shows."""
        for base in node.bases:
            if isinstance(base, ast.Subscript):  # `Client[int]`
                base = base.value
            if self._is_own_class(base):
                paths = self.classes[base.id]
                if paths is None:
                    return []
            else:
                paths = self._resolve(base)
            if paths:
                return paths
        return []

    def _is_own_class(self, node: ast.expr) -> bool:
        return (
            isinstance(node, ast.Name)
            and node.id in self.classes
            and not any(node.id in names for names in self.scopes[1:])
        )

    def _find_aliases(self, tree: ast.Module) -> None:
        """Fill `aliases` from module-level assignments."""
        for node in _scope_nodes(tree):
            match node:
                case ast.Assign(targets=targets, value=value):
                    pass
                case ast.AnnAssign(target=target, value=ast.expr() as value):
                    targets = [target]
                case _:
                    continue
            # In source order, so an alias of an alias resolves too.
            paths = self._resolve(value)
            for target in targets:
                if paths and isinstance(target, ast.Name) and self._bound_once(target.id):
                    self.aliases[target.id] = paths

    def visit(self, node: ast.AST) -> None:
        if isinstance(node, ast.ClassDef):
            self.supers.append((node.name, self._inherited_init(node)))
        # The scopes only matter for names that no import explains.
        if (self.wildcards or self.aliases or self.classes) and isinstance(node, _Scope):
            self.scopes.append(_bound_names(node))
            super().visit(node)
            self.scopes.pop()
        else:
            super().visit(node)
        if isinstance(node, ast.ClassDef):
            self.supers.pop()

    def _wanted(self, path: str) -> bool:
        return path.split(".", 1)[0] in self.roots

    def _resolve(self, node: ast.expr) -> list[tuple[str, str | None]]:
        """The wanted paths `node` can stand for, each with the wildcard import it is a guess from.

        `h.Client` with `import httpx as h` is `httpx.Client`, and so is `K` after
        `K = httpx.Client`. With `from httpx import *`, a name that nothing else in the file
        explains may be one of httpx's.
        """
        attributes = []
        while isinstance(node, ast.Attribute):
            attributes.append(node.attr)
            node = node.value
        if not isinstance(node, ast.Name):
            return []
        rest = [node.id, *reversed(attributes)]
        if node.id in self.bindings:
            path = ".".join([self.bindings[node.id], *rest[1:]])
            return [(path, None)] if self._wanted(path) else []
        if node.id in self.aliases and not any(node.id in names for names in self.scopes[1:]):
            return [
                (".".join([path, *rest[1:]]), wildcard) for path, wildcard in self.aliases[node.id]
            ]
        if node.id.startswith("_") or any(node.id in names for names in self.scopes):
            return []
        return [(".".join([module, *rest]), module) for module in self.wildcards]

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if self._wanted(alias.name):
                self.usages.append(Usage(alias.name, self.file, node.lineno))

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level or not node.module or not self._wanted(node.module):
            return
        for alias in node.names:
            path = node.module if alias.name == "*" else f"{node.module}.{alias.name}"
            self.usages.append(Usage(path, self.file, node.lineno))

    def _is_partial(self, node: ast.expr) -> bool:
        match node:
            case ast.Name(id=name):
                return self.bindings.get(name) == "functools.partial"
            case ast.Attribute(value=ast.Name(id=name), attr="partial"):
                return self.bindings.get(name) == "functools"
        return False

    def _init_through_subclass(self, callee: ast.expr) -> list[tuple[str, str | None]]:
        """The package's class that gets the arguments of `super().__init__(...)` or `Mine(...)`."""
        match callee:
            case ast.Name(id=name) if self._is_own_class(callee):
                return self.classes[name] or []
            case ast.Attribute(
                value=ast.Call(func=ast.Name(id="super"), args=args), attr="__init__"
            ) if self.supers:
                name, paths = self.supers[-1]
                # `super(Mine, self)` in `Mine` is `super()`. For another class it skips parents.
                if not args or (isinstance(args[0], ast.Name) and args[0].id == name):
                    return paths
        return []

    def visit_Call(self, node: ast.Call) -> None:
        callee, args = node.func, node.args
        if args and self._is_partial(callee):
            # `partial(httpx.get, proxies=1)` passes the arguments on to `httpx.get`. Those added
            # when the result is called are not known here.
            callee, args = args[0], args[1:]
        kind = "call"
        paths = self._resolve(callee)
        if not paths:
            kind = "init"
            paths = self._init_through_subclass(callee)
        if not paths:
            self.generic_visit(node)
            return

        positional = sum(not isinstance(a, ast.Starred) for a in args)
        if kind == "call" and isinstance(callee, ast.Attribute) and callee.attr == "__init__":
            # `httpx.Client.__init__(self, ...)` is the class call with `self` passed by hand.
            paths = [(path.removesuffix(".__init__"), wildcard) for path, wildcard in paths]
            if args and not isinstance(args[0], ast.Starred):
                positional -= 1
        self.usages.extend(
            Usage(
                path,
                self.file,
                node.lineno,
                kind=kind,
                positional_count=positional,
                keywords=frozenset(k.arg for k in node.keywords if k.arg is not None),
                unpacks_args=any(isinstance(a, ast.Starred) for a in args),
                unpacks_kwargs=any(k.arg is None for k in node.keywords),
                wildcard=wildcard,
            )
            for path, wildcard in paths
        )
        # The callee is recorded; its arguments may hold more usages.
        for child in [*args, *node.keywords]:
            self.visit(child)

    def _reference(self, node: ast.expr) -> None:
        paths = self._resolve(node)
        if not paths:
            self.generic_visit(node)
        self.usages.extend(
            Usage(path, self.file, node.lineno, wildcard=wildcard) for path, wildcard in paths
        )

    def visit_Attribute(self, node: ast.Attribute) -> None:
        self._reference(node)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            self._reference(node)


def _parse(
    file: Path, project: Path, unparsed: list[UnparsedFile] | None = None
) -> tuple[ast.Module, bytes] | None:
    """The file's syntax tree and content, or None, noted in `unparsed`, if it cannot be read or
    parsed."""
    try:
        content = file.read_bytes()
        return ast.parse(content, filename=str(file)), content
    except SyntaxError as error:
        reason = f"line {error.lineno}: {error.msg}" if error.lineno else error.msg
    except OSError as error:
        reason = error.strerror or str(error)
    except ValueError as error:
        reason = str(error)
    if unparsed is not None:
        unparsed.append(UnparsedFile(file.relative_to(project), reason))
    return None


def find_usages(
    files: list[Path],
    roots: set[str],
    project: Path,
    unparsed: list[UnparsedFile] | None = None,
) -> list[Usage]:
    """Usages of anything under the top-level modules `roots`, in the given files.

    Files are reported relative to `project`. Files that do not parse are skipped, and added
    to `unparsed` when it is given.
    """
    usages = []
    for file in files:
        parsed = _parse(file, project, unparsed)
        if parsed is None:
            continue
        tree, content = parsed
        visitor = _Visitor(file.relative_to(project), tree, roots)
        if visitor.has_usages:
            visitor.visit(tree)
        if visitor.usages:
            # Not `splitlines`: it also splits at characters that are no line break for Python.
            lines = decode_source(content).split("\n")
            usages.extend(replace(u, source=lines[u.line - 1].strip()) for u in visitor.usages)
    return usages


@dataclass(frozen=True)
class ImportedModule:
    # What is imported, as far as the import names it: `google.cloud.storage` for
    # `from google.cloud import storage`, even though `storage` may be a class, not a module.
    path: str
    file: Path
    line: int
    # Inside a `try` whose handlers catch ImportError: an optional dependency.
    optional: bool = False


# Handlers that mark an optional dependency. Broad ones (`except Exception:`, a bare
# `except:`) do not: they usually guard the code around the import, not the import itself.
_IMPORT_ERRORS = {"ImportError", "ModuleNotFoundError"}


def _catches_import_error(node: ast.Try | ast.TryStar) -> bool:
    for handler in node.handlers:
        if handler.type is None:
            continue
        types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
        if any(isinstance(t, ast.Name) and t.id in _IMPORT_ERRORS for t in types):
            return True
    return False


def _collect_imports(node: ast.AST, file: Path, optional: bool, found: list) -> None:
    if isinstance(node, ast.Import):
        found.extend(ImportedModule(a.name, file, node.lineno, optional) for a in node.names)
    elif isinstance(node, ast.ImportFrom):
        # Relative imports are the project's own code.
        if node.level == 0 and node.module:
            found.extend(
                ImportedModule(
                    node.module if a.name == "*" else f"{node.module}.{a.name}",
                    file,
                    node.lineno,
                    optional,
                )
                for a in node.names
            )
    elif isinstance(node, (ast.Try, ast.TryStar)):
        # Only the `try` body is guarded; imports in handlers, `else` and `finally` are not.
        guarded = optional or _catches_import_error(node)
        for child in node.body:
            _collect_imports(child, file, guarded, found)
        for child in [*node.handlers, *node.orelse, *node.finalbody]:
            _collect_imports(child, file, optional, found)
    else:
        for child in ast.iter_child_nodes(node):
            _collect_imports(child, file, optional, found)


def imported_modules(
    files: list[Path], project: Path, unparsed: list[UnparsedFile] | None = None
) -> list[ImportedModule]:
    """Every absolute import in the given files. Files are reported relative to `project`.

    Files that do not parse are skipped, and added to `unparsed` when it is given.
    """
    found: list[ImportedModule] = []
    for file in files:
        parsed = _parse(file, project, unparsed)
        if parsed is not None:
            _collect_imports(parsed[0], file.relative_to(project), False, found)
    return found
