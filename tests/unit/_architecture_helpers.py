"""Shared helpers for AST-based structural guard tests.

Used by tests/unit/test_architecture_*.py. Centralizes:

- AST parsing with mtime-keyed cache (safe under pytest-xdist worker forks)
- Source-file iteration (src/, workflows, compose)
- Cross-file anchor-consistency assertions (D25)
- Stale-allowlist detection helper (D23)
- Standard failure-message formatter (D26)

PR 2 commit 8 introduces the baseline (parse_module, iter_call_expressions,
src_python_files, repo_root). PR 4 commit 1 extends with workflow iteration,
the assertion helpers, and the failure-message formatter.
"""

from __future__ import annotations

import ast
import functools
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import uuid
import warnings
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, NamedTuple

import yaml

from tests._collection_manifest import unpublished_env

if TYPE_CHECKING:
    from sqlalchemy.orm import DeclarativeBase

# ---------------------------------------------------------------------------
# Repo-root anchor
# ---------------------------------------------------------------------------


def repo_root() -> Path:
    """Project root, computed once from this module's path."""
    return Path(__file__).resolve().parents[2]


# Module-level repo anchor
REPO_ROOT = Path(__file__).resolve().parents[2]
SCAN_DIRS = [REPO_ROOT / "src/core/tools", REPO_ROOT / "src/adapters"]


def rel(path: Path, root: Path = REPO_ROOT) -> str:
    """Return *path* relative to *root* (the repo root by default), ``/``-separated, for stable allowlist keys.

    A path outside the repo root has no stable key to give, so it returns its
    own absolute form rather than raising: every real caller scans repo paths,
    and the only out-of-root callers are tests driving a scanner over a tmp
    tree, where crashing on the key would mean the rule cannot be tested
    independently of whatever the repo happens to contain.
    """
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def safe_parse(filepath: Path) -> ast.Module | None:
    """Parse a Python file, returning None if missing or SyntaxError."""
    if not filepath.exists():
        return None
    try:
        return ast.parse(filepath.read_text(encoding="utf-8"), filename=str(filepath))
    except SyntaxError:
        return None


def iter_module_trees(scan_dirs: list[Path]) -> Iterator[tuple[ast.Module, str]]:
    """Yield ``(parsed_tree, repo_relative_path)`` for every ``.py`` under ``scan_dirs``.

    Parses through :func:`parse_module`, so the mtime-keyed cache is shared with
    every other guard rather than re-parsing the tree per guard, and so an
    UNPARSEABLE file raises instead of being silently skipped. The previous
    ``safe_parse`` form swallowed ``SyntaxError`` and dropped the file, which
    means a guard would have reported "no violations" on a source tree it could
    not read — a quiet failure, and the one kind of green this corpus must never
    produce. Measured when this changed: 297 ``.py`` under ``src/``, none
    unparseable, so the scan set moved for no existing caller.
    """
    for scan_dir in scan_dirs:
        if not scan_dir.exists():
            continue
        for py_file in sorted(scan_dir.rglob("*.py")):
            if is_untracked_repo_file(py_file):
                continue
            try:
                tree = parse_module(py_file)
            except FileNotFoundError:
                # VANISHED, which is not the same as unparseable and must not be
                # conflated with it. The listing above and the parse below are two
                # separate filesystem passes, and some guards write a real file into
                # the scanned tree for the duration of one case -- ast-grep scan has
                # no `--stdin-filename`, so a rule's `files:` glob can only be graded
                # by a real path (see `_PROBE_STEM` in
                # test_ast_grep_credential_header_ban.py). Under xdist another worker
                # deletes its probe between our two passes and the parse raises:
                # measured as `FileNotFoundError:
                # tests/unit/_synthetic_credential_probe_<hex>.py` failing
                # test_no_duplicate_module_defs on an unrelated run.
                #
                # Skipping is sound HERE and nowhere near the SyntaxError contract the
                # docstring defends: a file that no longer exists cannot hold a
                # violation, whereas one that cannot be parsed might hold any number.
                continue
            yield tree, rel(py_file)


#: The function :func:`function_name` names for code that no ``def`` encloses.
MODULE_LEVEL = "<module>"


def enclosing_function(node: ast.AST, outer: ast.AST) -> ast.AST:
    """The ``def`` that holds *node*, when *outer* holds the code around it.

    A ``def`` holds itself. Anything else (a lambda, a comprehension, a class body, a
    statement) is held by *outer*, which is the module outside every ``def``. The one rule
    behind :func:`walk_with_enclosing_function` (per node) and :func:`iter_scopes` (per
    scope), so every guard reports a row under the same function; :func:`function_name`
    gives the name the row is keyed by.
    """
    return node if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) else outer


def function_name(holder: ast.AST) -> str:
    """The name of a holder :func:`enclosing_function` gives: the ``def``'s own, else :data:`MODULE_LEVEL`."""
    return holder.name if isinstance(holder, ast.FunctionDef | ast.AsyncFunctionDef) else MODULE_LEVEL


def walk_with_enclosing_function(tree: ast.AST) -> Iterator[tuple[ast.AST, str]]:
    """Yield ``(node, enclosing_function_name)`` for every node in ``tree``; see :func:`enclosing_function`."""

    def visit(node: ast.AST, outer: ast.AST) -> Iterator[tuple[ast.AST, str]]:
        holder = enclosing_function(node, outer)
        yield node, function_name(holder)
        for child in ast.iter_child_nodes(node):
            yield from visit(child, holder)

    yield from visit(tree, tree)


def nodes_inside(*functions: ast.AST) -> frozenset[int]:
    """``id(node)`` for every node inside *functions*: each ``def`` itself and all it holds, a
    nested ``def``, lambda and comprehension included.

    Containment, the rule for a guard that asks what a function contains;
    :func:`enclosing_function` is the other question, the one ``def`` that holds a node.
    """
    return frozenset(id(node) for function in functions for node in ast.walk(function))


def inside_function(tree: ast.AST, name: str, *, class_name: str | None = None) -> frozenset[int]:
    """:func:`nodes_inside` every ``def`` named *name* in *tree*; with *class_name*, in that class only.

    The one answer for a guard that names a function by string. It RAISES when *tree* holds no
    such ``def``: a guard that reads a function which was renamed or deleted finds nothing in
    it and passes, as one scanning for a misspelled model would (:func:`mapped`).
    """
    owners: list[ast.AST] = (
        [node for node in ast.walk(tree) if isinstance(node, ast.ClassDef) and node.name == class_name]
        if class_name is not None
        else [tree]
    )
    functions = [
        node
        for owner in owners
        for node in ast.walk(owner)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == name
    ]
    if not functions:
        where = f"class {class_name}" if class_name is not None else "the module"
        raise AssertionError(f"no function named {name!r} in {where}: a guard that reads it finds nothing and passes")
    return nodes_inside(*functions)


def collect_error_aliases(tree: ast.AST) -> set[str]:
    """Collect local names that alias the adcp ``Error`` class."""
    aliases: set[str] = {"Error"}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        module = node.module or ""
        if "error" not in module.split("."):
            continue
        for alias in node.names:
            if alias.name == "Error":
                aliases.add(alias.asname or alias.name)
    return aliases


# ---------------------------------------------------------------------------
# AST parsing — mtime-keyed cache
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=4096)
def _parse_cached(path_str: str, _mtime: float) -> ast.Module:
    return ast.parse(Path(path_str).read_text(encoding="utf-8"), filename=path_str)


def parse_module(path: Path) -> ast.Module:
    """Parse a Python file. Cache key is (path, mtime) so edits invalidate."""
    return _parse_cached(str(path), path.stat().st_mtime)


# ---------------------------------------------------------------------------
# ORM model inventory — the one parse of src/core/database/models.py
# ---------------------------------------------------------------------------

MODELS_MODULE = REPO_ROOT / "src" / "core" / "database" / "models.py"


def models_module_tree() -> ast.Module:
    """Parsed ``src/core/database/models.py``, shared by every guard that reads it.

    Four guards independently parsed this file before this accessor existed. It is
    the same mtime-keyed ``parse_module`` cache underneath, so the parse happens
    once per session however many guards ask for it.
    """
    return parse_module(MODELS_MODULE)


def _orm_model_class_defs() -> Iterator[ast.ClassDef]:
    """Yield the ``ClassDef`` of every ORM model declared in ``models.py``.

    Private to the unique-key inventory below, which has to read what a class DECLARES
    (``__table_args__``, ``unique=True``). Which classes are mapped is :func:`orm_classes`,
    so a class is kept only when the mapper maps its name.
    """
    mapped = orm_classes()
    for node in ast.walk(models_module_tree()):
        if isinstance(node, ast.ClassDef) and node.name in mapped:
            yield node


class UniqueKey(NamedTuple):
    """One declared uniqueness promise on an ORM model.

    ``usable`` is False when the declaration cannot be expressed as a plain set of
    column names — an expression index, or a partial index whose promise holds only
    for the rows its ``WHERE`` admits. Such a key is RECORDED and excluded, never
    truncated to the column subset it happens to mention: ``uq_accounts_natural_key``
    reduced to ``{tenant_id, operator}`` would assert a uniqueness the database never
    promised, and any pre-check on that pair would then look like a full key check.
    """

    model: str
    name: str
    columns: frozenset[str]
    kind: str  # unique-constraint | unique-index | column-unique | composite-pk
    usable: bool
    reason: str  # why unusable; "" when usable


def _true_kwarg(call: ast.Call, name: str) -> bool:
    return any(kw.arg == name and isinstance(kw.value, ast.Constant) and kw.value.value is True for kw in call.keywords)


def _has_kwarg(call: ast.Call, name: str) -> bool:
    return any(kw.arg == name for kw in call.keywords)


def _string_columns(args: list[ast.expr]) -> tuple[frozenset[str], int]:
    """Split positional column args into literal names and a count of expression args."""
    names = {a.value for a in args if isinstance(a, ast.Constant) and isinstance(a.value, str)}
    return frozenset(names), len(args) - len(names)


def _class_body_column_assignments(cls: ast.ClassDef) -> Iterator[tuple[str, ast.Call]]:
    """Yield ``(column_name, mapped_column_call)`` for each column declared on *cls*."""
    for stmt in cls.body:
        target: str | None = None
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            target = stmt.target.id
        elif isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            target = stmt.targets[0].id
        if target is None:
            continue
        value = stmt.value
        if not isinstance(value, ast.Call):
            continue
        func_name = value.func.attr if isinstance(value.func, ast.Attribute) else getattr(value.func, "id", None)
        if func_name in {"mapped_column", "Column"}:
            yield target, value


def _table_args_calls(cls: ast.ClassDef) -> Iterator[ast.Call]:
    """Yield each constraint/index call inside the class's ``__table_args__``."""
    for stmt in cls.body:
        if not isinstance(stmt, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id == "__table_args__" for t in stmt.targets):
            continue
        elements = stmt.value.elts if isinstance(stmt.value, ast.Tuple | ast.List) else [stmt.value]
        for element in elements:
            if isinstance(element, ast.Call):
                yield element


def _model_unique_keys(cls: ast.ClassDef) -> Iterator[UniqueKey]:
    primary_key_columns: list[str] = []
    for column, call in _class_body_column_assignments(cls):
        if _true_kwarg(call, "primary_key"):
            primary_key_columns.append(column)
        if _true_kwarg(call, "unique"):
            yield UniqueKey(cls.name, f"{cls.name}.{column}", frozenset({column}), "column-unique", True, "")

    for call in _table_args_calls(cls):
        func_name = call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", None)
        if func_name == "UniqueConstraint":
            columns, expressions = _string_columns(list(call.args))
            name = next(
                (kw.value.value for kw in call.keywords if kw.arg == "name" and isinstance(kw.value, ast.Constant)),
                f"<unnamed uq on {cls.name}>",
            )
            reason = "expression column(s)" if expressions else ""
            yield UniqueKey(cls.name, name, columns, "unique-constraint", not reason, reason)
        elif func_name == "Index" and _true_kwarg(call, "unique") and call.args:
            first = call.args[0]
            name = first.value if isinstance(first, ast.Constant) else f"<unnamed index on {cls.name}>"
            columns, expressions = _string_columns(list(call.args[1:]))
            reasons = []
            if expressions:
                reasons.append(f"{expressions} expression column(s)")
            if _has_kwarg(call, "postgresql_where"):
                reasons.append("partial (postgresql_where)")
            reason = ", ".join(reasons)
            yield UniqueKey(cls.name, name, columns, "unique-index", not reason, reason)

    # A composite PRIMARY KEY is a unique index too — and it is the only uniqueness
    # several models have (PropertyTag, AuthorizedProperty). Single-column primary
    # keys are excluded: a pre-check on a surrogate id is a plain existence lookup,
    # not the contested-write shape this inventory exists to describe.
    if len(primary_key_columns) >= 2:
        yield UniqueKey(cls.name, f"{cls.name.lower()}_pkey", frozenset(primary_key_columns), "composite-pk", True, "")


@functools.lru_cache(maxsize=1)
def _unique_key_constraints_cached(_mtime: float) -> tuple[UniqueKey, ...]:
    return tuple(key for cls in _orm_model_class_defs() for key in _model_unique_keys(cls))


def unique_key_constraints() -> tuple[UniqueKey, ...]:
    """Every uniqueness promise declared in ``models.py``, usable and not.

    Covers all four declaration forms, because each is the ONLY form for at least
    one model: ``UniqueConstraint`` in ``__table_args__``, ``Index(..., unique=True)``
    (``ix_tenants_virtual_host``), column-level ``unique=True`` (``Tenant.subdomain``,
    ``Principal.access_token``) and composite ``primary_key=True`` (``PropertyTag``,
    ``AuthorizedProperty``). A ``UniqueConstraint``-only extractor sees none of the
    tenant keys at all.
    """
    return _unique_key_constraints_cached(MODELS_MODULE.stat().st_mtime)


def usable_unique_keys_by_model() -> dict[str, frozenset[frozenset[str]]]:
    """Model name → the column-name tuples the database really enforces as unique."""
    by_model: dict[str, set[frozenset[str]]] = {}
    for key in unique_key_constraints():
        if key.usable and key.columns:
            by_model.setdefault(key.model, set()).add(key.columns)
    return {model: frozenset(tuples) for model, tuples in by_model.items()}


# ---------------------------------------------------------------------------
# Shared guard predicates
# ---------------------------------------------------------------------------


def handles_integrity_error(handler: ast.ExceptHandler) -> bool:
    """True when this except clause catches IntegrityError (alone or in a tuple)."""
    node = handler.type
    if node is None:
        return False
    candidates = node.elts if isinstance(node, ast.Tuple) else [node]
    for candidate in candidates:
        name = candidate.attr if isinstance(candidate, ast.Attribute) else getattr(candidate, "id", None)
        if name == "IntegrityError":
            return True
    return False


# ---------------------------------------------------------------------------
# Whole-tree source indexing for import-resolving guards
#
# Guards that resolve a bare name to the function it refers to all need the same
# three things: a repo-relative path -> dotted module name, a per-module
# ``from x import y`` map, and one parse pass over a {relpath: source} dict.
# They live here rather than in each guard so a resolution fix reaches every
# guard at once (CLAUDE.md DRY invariant; pylint R0801 in
# ``.pre-commit-hooks/check_code_duplication.py`` enforces it).
# ---------------------------------------------------------------------------


def module_name_for(relpath: str) -> str:
    """``src/core/tools/creatives/_sync.py`` -> ``src.core.tools.creatives._sync``."""
    return relpath[:-3].replace("/", ".").removesuffix(".__init__")


def _package(relpath: str) -> str:
    """The package a relative import in *relpath* resolves against: an ``__init__.py``'s own, else its parent."""
    module = module_name_for(relpath)
    return module if relpath.endswith("__init__.py") else module.rsplit(".", 1)[0]


def _from_module(node: ast.ImportFrom, package: str) -> str:
    """The module ``from <module> import ...`` reads, a relative one resolved against *package*."""
    if not node.level:
        return node.module or ""
    base = package.rsplit(".", node.level - 1)[0] if node.level > 1 else package
    return f"{base}.{node.module}" if node.module else base


def import_map(relpath: str, tree: ast.Module) -> dict[str, tuple[str, str]]:
    """Local name -> (module, original name), for ``from x import y`` including relative.

    One map for the whole file, so a later import of a name overwrites an earlier one
    whichever scope holds either. Which class a query node denotes is not read from here:
    imports bind per scope there (:class:`QueryBindings`).
    """
    package = _package(relpath)
    mapping: dict[str, tuple[str, str]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        target = _from_module(node, package)
        for alias in node.names:
            mapping[alias.asname or alias.name] = (target, alias.name)
    return mapping


#: The models module's dotted name: what an ORM-class import binding must come from.
ORM_MODELS_MODULE = module_name_for(rel(MODELS_MODULE))


# ---------------------------------------------------------------------------
# Query-entity resolution shared by the ORM guards
#
# Each question a guard asks about a query is answered here, once: which classes are
# mapped (``orm_classes``, and ``mapped`` for a name a guard writes down), what a scope
# sees and which function holds it (``iter_scopes``), how a chain is walked
# (``select_chain``), which statement a local name holds (``fold_name``), where a
# statement starts and which class it addresses (``statement_root``,
# ``statement_entity``), which class a ``select(...)`` addresses (``select_entity``),
# which class any node denotes (``orm_references``), which queries a module builds
# (``iter_queries``), which entity a ``filter_by`` reads (``filter_by_entity``) and which
# columns a query filters on (``filtered_columns``). The same holds for a construction:
# which mapped class a call constructs (``iter_constructions``), which mapped classes a named
# function builds (``models_constructed_by``) and which classes of a package a function
# constructs (``constructed_classes``, over ``iter_imported_calls``).
# A guard that answers one of them itself is a second answer, and the two drift: one line
# was a raw-select violation in one guard and unresolved in another.
#
# Those that read a whole module (``query_bindings``, ``iter_scopes``, ``orm_references``,
# ``iter_constructions``, ``models_constructed_by``, ``iter_imported_calls``,
# ``constructed_classes``, ``iter_queries``) take it as ``(tree, relpath)``, the order
# ``iter_module_trees`` yields and a ``scan_rows``
# detector receives. A record of a site (``Scope``, ``Construction``, ``ImportedCall``,
# ``Query``) names the function that holds the site (``function``) and carries that
# function's ``def`` (``holder``).
# ---------------------------------------------------------------------------


@functools.cache
def orm_classes() -> Mapping[str, type[DeclarativeBase]]:
    """Every mapped class by name, from the live SQLAlchemy registry.

    Imported lazily: most guards never need the models, and importing them pulls in the
    whole ORM. A guard that asks which classes are mapped reads this rather than building
    its own answer from ``Base.registry.mappers`` or from the class definitions in
    ``models.py``.
    """
    from src.core.database.models import Base

    return MappingProxyType({mapper.class_.__name__: mapper.class_ for mapper in Base.registry.mappers})


def classes_mapping(column: str) -> frozenset[str]:
    """The name of every mapped class that maps a column named *column*, and never none.

    A guard about the models that share a column (the Creative family shares ``creative_id``)
    reads the family here, so a model that gains the column joins it without a guard being
    edited, and a column no model maps fails here instead of matching nothing.
    """
    from sqlalchemy import inspect

    names = frozenset(name for name, cls in orm_classes().items() if column in inspect(cls).column_attrs)
    assert names, f"no mapped class maps a column named {column!r}"
    return names


def mapped(*names: str) -> frozenset[str]:
    """*names*, each the name of a class the mapper maps, else an ``AssertionError``.

    The one way a guard names a model by string: a guard that scans for a renamed or
    misspelled model finds nothing and passes, so the name is checked against
    :func:`orm_classes` where the scan runs, and the rename fails there.
    """
    unknown = sorted(set(names) - set(orm_classes()))
    if unknown:
        raise AssertionError(f"no mapper maps {unknown}: a guard scanning for that name finds nothing and passes")
    return frozenset(names)


#: Where ``select`` may be imported from to count as SQLAlchemy's. ``from sqlalchemy import
#: select`` is the one spelling under ``src/`` and ``scripts/``; the other three re-export
#: the same object.
SELECT_MODULES = frozenset({"sqlalchemy", "sqlalchemy.sql", "sqlalchemy.sql.expression", "sqlalchemy.future"})

#: What an import of SQLAlchemy's ``select`` binds (:func:`_import_target`).
_SELECT_TARGETS = frozenset(f"{module}.select" for module in SELECT_MODULES)

#: The ``Select`` methods that join. ``Select._filter_by_zero`` reads its answer from the last.
SELECT_JOIN_METHODS = frozenset({"join", "outerjoin", "join_from"})

#: The ``Select`` methods that filter rows: what a guard grading one query's predicates reads.
SELECT_FILTER_METHODS = frozenset({"where", "filter", "filter_by"})

#: The ``Select`` methods a chain may be walked through. None of them changes the selected
#: columns, so the statement on the far side addresses the same entity. A method outside
#: this set (``with_only_columns``, ``add_columns``, ``subquery``, ``union``...) ends the walk.
SELECT_CHAIN_METHODS = (
    SELECT_JOIN_METHODS
    | SELECT_FILTER_METHODS
    | frozenset(
        {
            "order_by",
            "group_by",
            "having",
            "limit",
            "offset",
            "options",
            "distinct",
            "execution_options",
            "with_for_update",
            "select_from",
        }
    )
)


def select_chain(expr: ast.expr, methods: frozenset[str]) -> tuple[ast.expr, list[ast.Call]]:
    """Unwrap ``base.m1(...).m2(...)`` into ``(base, [m2 call, m1 call])``: calls OUTERMOST first.

    The walk crosses a method call only when its name is in *methods* (one of the constants
    above) and stops at anything else -- a ``select(...)``, a local name, a method outside the
    set -- which is the base. Every guard that walks a query chain walks it here, so a method
    that ends resolution for one guard ends it for all of them.
    """
    calls: list[ast.Call] = []
    while isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute) and expr.func.attr in methods:
        calls.append(expr)
        expr = expr.func.value
    return expr, calls


#: Nodes that open a scope of their own: a name bound inside one is not bound in the
#: enclosing scope, and a name the enclosing scope binds is read through, not rebound.
SCOPE_NODES: tuple[type[ast.AST], ...] = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.Lambda,
    ast.ClassDef,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
)


def _import_target(node: ast.Import | ast.ImportFrom, alias: ast.alias, package: str) -> str:
    """The dotted name *alias* binds: ``from m import a`` -> ``m.a``, ``import a.b as x`` -> ``a.b``,
    ``import a.b`` -> ``a`` (the name it binds)."""
    if isinstance(node, ast.ImportFrom):
        return f"{_from_module(node, package)}.{alias.name}"
    return alias.name if alias.asname else alias.name.split(".", 1)[0]


def _orm_bindings(imports: Mapping[str, str]) -> dict[str, str]:
    """Local name -> ORM class name, for every name *imports* binds to a class the mapper maps.

    *imports* is one scope's import view (:attr:`QueryBindings.imports`): ``from
    src.core.database.models import User as DBUser`` -> ``{"DBUser": "User"}``, and an
    unaliased import maps to itself. A name ``models.py`` exports that no mapper maps (an
    enum, a helper) is no class. The input to the scope view only: which class a node
    denotes is :func:`orm_references`'s answer, so a Pydantic ``Product`` is never graded as
    the ORM one and an alias cannot hide a model (four raw selects did until #2128).
    """
    classes, prefix = orm_classes(), f"{ORM_MODELS_MODULE}."
    return {
        local: target.removeprefix(prefix)
        for local, target in imports.items()
        if target.startswith(prefix) and target.removeprefix(prefix) in classes
    }


class QueryBindings(NamedTuple):
    """What a scope's imports let a query resolver see.

    ``imports`` is every name the scope sees bound by an import statement, and by nothing
    else, with what it imports (:func:`_import_target`). A name the scope ALSO binds another
    way (``def select``, ``User = ...``, a parameter), or imports twice from two places, is
    absent: a read may see either binding. The other three are what a query resolver reads
    off it: ``orm`` is :func:`_orm_bindings` (local name -> ORM class name), ``models`` the
    names bound to ``models.py`` itself (``from src.core.database import models``,
    ``import src.core.database.models as m``) and ``select`` the names bound to SQLAlchemy's
    ``select``. ``package`` is what a relative import in the module resolves against.
    """

    imports: dict[str, str]
    orm: dict[str, str]
    models: frozenset[str]
    select: frozenset[str]
    package: str

    @classmethod
    def of(cls, imports: dict[str, str], package: str) -> QueryBindings:
        """The view of *imports*, with the three kinds a query resolver reads derived from it."""
        return cls(
            imports=imports,
            orm=_orm_bindings(imports),
            models=frozenset(local for local, target in imports.items() if target == ORM_MODELS_MODULE),
            select=frozenset(local for local, target in imports.items() if target in _SELECT_TARGETS),
            package=package,
        )

    def in_scope(self, scope: ast.AST) -> QueryBindings:
        """These bindings as seen inside *scope*.

        A name *scope* binds itself (:func:`scope_bound_names`) shadows the enclosing binding.
        It resolves again only when *scope*'s own imports are its one binding there and agree
        on what they import: then it is that import, for *scope* and the scopes nested in it.
        """
        plain, other, imported = _bindings(scope)
        bound_otherwise = other | set(plain)
        imports = {
            local: target
            for local, target in self.imports.items()
            if local not in bound_otherwise and local not in imported
        }
        for local, statements in imported.items():
            targets = {_import_target(node, alias, self.package) for node, alias in statements}
            if len(targets) == 1 and local not in bound_otherwise:
                imports[local] = targets.pop()
        return QueryBindings.of(imports, self.package)


def query_bindings(tree: ast.Module, relpath: str) -> QueryBindings:
    """The module scope's view of its imports; see :class:`QueryBindings`.

    ``(tree, relpath)``, like the resolver's other helpers that read a whole module: the
    order :func:`iter_module_trees` yields and a :func:`scan_rows` detector receives.
    """
    return QueryBindings.of({}, _package(relpath)).in_scope(tree)


def _class_named(expr: ast.expr, bindings: QueryBindings) -> str | None:
    """The mapped class *expr* itself names: ``M`` by import, or ``<models module>.M``, else None."""
    if isinstance(expr, ast.Name):
        return bindings.orm.get(expr.id)
    if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name) and expr.value.id in bindings.models:
        return expr.attr if expr.attr in orm_classes() else None
    return None


def orm_entity(expr: ast.expr | None, bindings: QueryBindings) -> str | None:
    """The ORM class *expr* names as *bindings* see it, else None.

    ``M`` and ``M.column`` name ``M`` when ``M`` is imported from ``models.py``, and
    ``models.M`` and ``models.M.column`` name it when ``models`` is bound to the models
    module and the mapper maps ``M``. Anything deeper, a call, or a relationship such as
    ``M.tenant`` once it is joined is None (the caller decides whether an attribute may stand
    for its class; ``select(M.column)`` may, because ``Select._filter_by_zero`` takes the
    first raw column's entity).
    """
    if expr is None:
        return None
    if (named := _class_named(expr, bindings)) is not None:
        return named
    return _class_named(expr.value, bindings) if isinstance(expr, ast.Attribute) else None


def select_entity(call: ast.Call, bindings: QueryBindings) -> str | None:
    """The ORM class a ``select(...)`` call addresses, else None.

    ``select(M)``, ``select(M.column)`` and ``select(models.M)`` all address ``M``, when
    ``select`` is SQLAlchemy's by import and ``M`` is a mapped class by import
    (:func:`orm_entity`), as *bindings* (the call's scope) sees them. A module-local
    ``def select``, ``sa.select(M)``, a Pydantic namesake, ``select(func.count())`` and a
    legacy ``session.query(M)`` are all None.
    """
    if not (isinstance(call.func, ast.Name) and call.func.id in bindings.select and call.args):
        return None
    return orm_entity(call.args[0], bindings)


def scope_nodes(scope: ast.AST) -> Iterator[ast.AST]:
    """*scope*'s own nodes in source order.

    A nested scope (:data:`SCOPE_NODES`) is yielded as one node and not entered: what it
    binds is its own. Not entering it also skips its decorators, defaults and annotations,
    which Python evaluates in *scope*; those are seen when the nested scope is walked as a
    scope of its own, so every node is visited under exactly one scope.
    """
    for child in ast.iter_child_nodes(scope):
        yield child
        if not isinstance(child, SCOPE_NODES):
            yield from scope_nodes(child)


def _arguments(scope: ast.AST) -> Iterator[str]:
    if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        args = scope.args
        for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg):
            if arg is not None:
                yield arg.arg


def _bound_by_statement(node: ast.AST) -> Iterator[str]:
    """Names *node* binds other than through an ``ast.Name`` store or an import."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        yield node.name
    elif isinstance(node, ast.ExceptHandler) and node.name:
        yield node.name
    elif isinstance(node, (ast.Global, ast.Nonlocal)):
        yield from node.names
    elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
        yield node.name
    elif isinstance(node, ast.MatchMapping) and node.rest:
        yield node.rest


#: One import of a name: the statement and the alias in it that binds the name.
_Import = tuple[ast.Import | ast.ImportFrom, ast.alias]


def _bindings(scope: ast.AST) -> tuple[dict[str, list[ast.expr]], set[str], dict[str, list[_Import]]]:
    """``(plain, other, imported)`` for *scope*: the values bound by plain ``name = value``
    statements; every name bound by any other form except an import statement -- parameter,
    ``for`` / ``with ... as`` / ``except ... as`` target, tuple unpacking, ``+=``, annotated or
    walrus assignment, ``def``, ``class``, ``global`` / ``nonlocal``, ``match`` capture,
    ``del``; and the imports that bind each name, an import being a binding of the scope whose
    own nodes hold it, as Python binds it (``from m import *`` binds no name it can tell)."""
    plain: dict[str, list[ast.expr]] = {}
    other: set[str] = set(_arguments(scope))
    imported: dict[str, list[_Import]] = {}
    plain_targets: set[int] = set()
    for node in scope_nodes(scope):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            plain.setdefault(node.targets[0].id, []).append(node.value)
            plain_targets.add(id(node.targets[0]))
        elif (
            isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)) and id(node) not in plain_targets
        ):
            other.add(node.id)
        elif isinstance(node, ast.Import | ast.ImportFrom):
            for alias in node.names:
                if alias.name != "*":
                    imported.setdefault(alias.asname or alias.name.split(".", 1)[0], []).append((node, alias))
        else:
            other.update(_bound_by_statement(node))
    return plain, other, imported


def scope_bindings(scope: ast.AST) -> dict[str, list[ast.expr]]:
    """Name -> the values bound to it in *scope*, in source order, for names bound ONLY by
    plain ``name = value`` statements.

    A name *scope* also binds another way (see :func:`_bindings`), an import included, is
    absent: a resolver cannot know which binding a later read sees, so it must not guess. A
    comprehension or lambda is a scope of its own (:data:`SCOPE_NODES`), so its targets never
    reach here and a name it shares with the enclosing scope is two names.
    """
    plain, other, imported = _bindings(scope)
    return {name: values for name, values in plain.items() if name not in other and name not in imported}


def scope_bound_names(scope: ast.AST) -> set[str]:
    """Every name *scope* binds, by any form: plain assignment and import statements included.

    Inside such a scope a binding of the same spelling in an enclosing scope (``select``, a
    model) is shadowed; :meth:`QueryBindings.in_scope` applies this, and gives back a name
    the scope binds by its own import alone.
    """
    plain, other, imported = _bindings(scope)
    return other | set(plain) | set(imported)


class Fold(NamedTuple):
    """The statement :func:`fold_name` reads a local name as."""

    #: The call the statement starts from: ``select(...)`` or ``<session>.query(...)``.
    root: ast.Call
    #: Every chain call folded onto *root*, outermost (latest) first, as :func:`select_chain` orders them.
    calls: list[ast.Call]
    #: A read of the name may see a statement other than this one.
    opaque: bool


def statement_root(expr: ast.expr, bindings: QueryBindings) -> ast.Call | None:
    """*expr* when a statement starts there: SQLAlchemy's ``select(...)`` by import, or a legacy
    ``<session>.query(...)``. Else None."""
    if isinstance(expr, ast.Call):
        func = expr.func
        if (isinstance(func, ast.Name) and func.id in bindings.select) or (
            isinstance(func, ast.Attribute) and func.attr == "query"
        ):
            return expr
    return None


def statement_entity(root: ast.Call, bindings: QueryBindings) -> str | None:
    """The ORM class the statement starting at *root* (:func:`statement_root`) addresses, else None.

    ``select(M)`` and ``select(M.column)`` through :func:`select_entity`, ``<session>.query(M)``
    and ``.query(M.column)`` through :func:`orm_entity` on the first argument. Each root
    :func:`statement_root` accepts has rows in
    ``test_architecture_helpers_contract.py::test_statement_entity_answers_for_each_statement_root``.
    """
    if isinstance(root.func, ast.Attribute) and root.func.attr == "query":
        return orm_entity(root.args[0], bindings) if root.args else None
    return select_entity(root, bindings)


def fold_name(
    name: str,
    assigned: Mapping[str, list[ast.expr]],
    bindings: QueryBindings,
    *,
    before: tuple[int, int] | None = None,
) -> Fold | None:
    """The statement local *name* holds, folded from its bindings in source order, else None.

    *assigned* is the scope's :func:`scope_bindings`, *bindings* the imports it sees
    (:func:`iter_scopes`). A binding whose chain (:func:`select_chain`) starts at a statement
    (:func:`statement_root`) starts the fold, and so does one that starts at another name
    holding one (``stmt = base.where(...)``); ``name = name.<chain>`` folds its calls onto the
    earlier ones.

    With no *before* the fold is every binding: the statement the name ends up holding. A read
    of the name written at *before* (line, column) holds what the name held there: a generative
    call leaves the earlier statement as it was, so the fold is the bindings whose value ends
    ahead of the read and none after. That is how a name made from another is read
    (``q = s.where(...)`` folds the bindings of ``s`` written before it), and how a chain on
    the name is (:func:`iter_queries`).

    The fold is ``opaque`` when the read may see a statement other than the one returned:
    after a rebind it cannot read (``s = wrap(s)``), whose calls folded so far are kept, when
    the name holds a second statement (bound in a branch, or reused), or when the name is
    bound again after the read (a loop may run that binding first). What opaque means is each
    guard's decision. None when no binding ahead of the read starts a statement.
    """
    return _fold(name, assigned, bindings, frozenset(), before=before)


def _end(node: ast.expr) -> tuple[int, int]:
    """Where *node* ends in its source, as (line, column)."""
    assert node.end_lineno is not None and node.end_col_offset is not None, "a node parsed from source ends somewhere"
    return node.end_lineno, node.end_col_offset


def _fold(
    name: str,
    assigned: Mapping[str, list[ast.expr]],
    bindings: QueryBindings,
    resolving: frozenset[str],
    *,
    before: tuple[int, int] | None,
) -> Fold | None:
    """:func:`fold_name`; *resolving* holds the names the fold is already being read for."""
    if name in resolving:
        return None  # a = b.where(...); b = a.where(...)
    values = assigned.get(name, ())
    # A binding is ahead of a read once its whole value is written: a read inside the value of
    # ``s = s.where(M.id.in_(s.limit(3)))`` sees none of that binding.
    visible = [value for value in values if before is None or _end(value) <= before]
    fold: Fold | None = None
    opaque = len(visible) < len(values)  # bound again after the read: a loop may run that binding first
    for position, value in enumerate(visible):
        base, calls = select_chain(value, SELECT_CHAIN_METHODS)
        if isinstance(base, ast.Name) and base.id == name:
            if fold is None:
                opaque = True  # extends a value the fold could not read
            else:
                fold = fold._replace(calls=calls + fold.calls)
            continue
        if (root := statement_root(base, bindings)) is not None:
            start = Fold(root, calls, opaque=False)
        elif isinstance(base, ast.Name) and (
            other := _fold(base.id, assigned, bindings, resolving | {name}, before=(base.lineno, base.col_offset))
        ):
            start = Fold(other.root, calls + other.calls, other.opaque)
        else:
            opaque = True  # a rebind the fold cannot read: what it folded so far stands
            continue
        opaque = opaque or start.opaque or position > 0  # position > 0: the name held another value
        fold = start
    return fold._replace(opaque=opaque) if fold else None


class Scope(NamedTuple):
    """One scope of a module, as :func:`iter_scopes` reads it."""

    #: The scope's own node: the module, a ``def``, a lambda, a class body or a comprehension.
    node: ast.AST
    #: What the scope's imports let a resolver see.
    bindings: QueryBindings
    #: The name of the function that holds the scope (:func:`function_name`): what a row is keyed by.
    function: str
    #: That function's ``def``, else the module. It tells apart two functions of one name.
    holder: ast.AST


def iter_scopes(tree: ast.Module, relpath: str) -> Iterator[Scope]:
    """Every scope in *tree*, the module first, each with the query bindings it sees and the
    function that holds it, by name and by node.

    The module sees :func:`query_bindings`. A nested scope sees what its
    enclosing scope sees, minus what it binds itself and plus what it imports itself
    (:meth:`QueryBindings.in_scope`), so ``def f(select): return lambda: select(User)``
    resolves nothing inside the lambda, and an import inside one function binds nothing in
    another. A class body is the exception Python makes: what it binds is invisible to the
    functions nested in it, so they see what the class's enclosing scope sees. With
    :func:`scope_nodes`, every node is visited under exactly one scope.

    The holder is :func:`enclosing_function`'s: the ``def`` itself, else the innermost ``def``
    around the scope, else the module; a lambda, comprehension or class body is held by the
    function around it. Its name (:func:`function_name`) is what a guard keys a row by, and
    the node tells apart two functions of one name.
    """
    bindings = query_bindings(tree, relpath)
    # (scope, what it sees, what the scopes nested in it inherit, the def that holds it)
    pending: list[tuple[ast.AST, QueryBindings, QueryBindings, ast.AST]] = [(tree, bindings, bindings, tree)]
    while pending:
        scope, view, inherited, holder = pending.pop()
        yield Scope(scope, view, function_name(holder), holder)
        nested = [node for node in scope_nodes(scope) if isinstance(node, SCOPE_NODES)]
        for node in reversed(nested):
            node_view = inherited.in_scope(node)
            inherits = inherited if isinstance(node, ast.ClassDef) else node_view
            pending.append((node, node_view, inherits, enclosing_function(node, holder)))


def orm_references(tree: ast.Module, relpath: str) -> dict[int, str]:
    """``id(node)`` -> ORM class name, for every node in *tree* that denotes a mapped class.

    Three kinds of node: an ``ast.Name`` bound to a mapped class imported from ``models.py``
    (``DBUser`` after ``import User as DBUser`` -> ``"User"``); ``<models module>.M``
    (``models.User`` after ``from src.core.database import models``); and a statement root
    (:func:`statement_root`) whose statement addresses one (:func:`statement_entity`):
    ``select(User)``, ``select(User.email)``, ``session.query(User)``. Each resolves with the
    bindings of the scope it is read in (:func:`iter_scopes`), so a parameter, a local
    ``def select``, a comprehension variable or a local import that shadows an import
    resolves to nothing, and an import inside one function binds nothing in another. Keyed by
    node identity, so it answers for this *tree* only. It is what :func:`iter_queries` reads a
    query's classes from; a guard that asks which class a call constructs reads
    :func:`iter_constructions`.
    """
    references: dict[int, str] = {}
    for scope in iter_scopes(tree, relpath):
        for node in scope_nodes(scope.node):
            if isinstance(node, ast.Name | ast.Attribute):
                named = _class_named(node, scope.bindings)
            elif isinstance(node, ast.Call) and statement_root(node, scope.bindings) is not None:
                named = statement_entity(node, scope.bindings)
            else:
                continue
            if named is not None:
                references[id(node)] = named
    return references


class Construction(NamedTuple):
    """One call that constructs a mapped class, as :func:`iter_constructions` reads it."""

    #: The constructing call.
    call: ast.Call
    #: The mapped class its callee denotes.
    model: str
    #: The name of the function that holds the call, and its ``def`` (:class:`Scope`).
    function: str
    holder: ast.AST


def iter_constructions(tree: ast.Module, relpath: str) -> Iterator[Construction]:
    """Every call in *tree* that constructs a mapped class: ``M(...)``, ``M`` imported from
    ``models.py`` under any alias, or ``models.M(...)`` through the models module.

    The callee resolves with the bindings of the scope that makes the call
    (:func:`iter_scopes`), so a Pydantic namesake, a parameter or a local of the class's name
    and another object's attribute construct nothing. A guard that asks which mapped class a
    call constructs, or which a function builds, asks here.
    """
    for scope in iter_scopes(tree, relpath):
        for node in scope_nodes(scope.node):
            if isinstance(node, ast.Call) and (model := _class_named(node.func, scope.bindings)) is not None:
                yield Construction(node, model, scope.function, scope.holder)


def module_function(tree: ast.Module, name: str) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    """The module-level ``def`` or ``async def`` that binds *name* in *tree*, else None.

    What ``from module import name`` gives a caller when the name is a function: a method, a
    nested ``def``, a class and a constant of that name are not it. The last ``def`` of the
    name wins, as it does when the module runs.
    """
    functions = [
        node for node in tree.body if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == name
    ]
    return functions[-1] if functions else None


def models_constructed_by(tree: ast.Module, relpath: str, function: str) -> frozenset[str]:
    """Every mapped class a call to the module-level function *function* of *tree* constructs.

    The constructions are :func:`iter_constructions`'s, anywhere inside the function
    (:func:`nodes_inside`), and inside each module-level function of *tree* it calls, followed
    in turn (:func:`called_function_names`): a builder that delegates to a private helper
    builds what the helper builds. ``def`` and ``async def`` both count
    (:func:`module_function`). Empty when *tree* binds *function* to no function, so a caller
    that follows imports may ask about a class or a constant. A guard that asks which rows a
    named function builds asks here.
    """
    constructions = list(iter_constructions(tree, relpath))
    built: set[str] = set()
    visited: set[str] = set()
    pending = {function}
    while pending:
        name = pending.pop()
        visited.add(name)
        if (definition := module_function(tree, name)) is None:
            continue
        inside = nodes_inside(definition)
        built |= {construction.model for construction in constructions if id(construction.call) in inside}
        pending |= called_function_names(definition) - visited
    return frozenset(built)


class ImportedCall(NamedTuple):
    """One call whose callee its own scope binds by import, as :func:`iter_imported_calls` reads it."""

    #: The call.
    call: ast.Call
    #: The dotted name its callee imports (:attr:`QueryBindings.imports`).
    target: str
    #: The name of the function that holds the call, and its ``def`` (:class:`Scope`).
    function: str
    holder: ast.AST


def iter_imported_calls(tree: ast.Module, relpath: str) -> Iterator[ImportedCall]:
    """Every call in *tree* whose callee is a bare name the call's own scope binds by import.

    The target is read with the bindings of the scope that holds the call
    (:func:`iter_scopes`): a parameter or a local rebinding of the name is no import, and an
    import inside one function binds nothing in another. A guard that asks which imported
    class or function a call invokes asks here; the name in a comment or a string is no call.
    """
    for scope in iter_scopes(tree, relpath):
        imports = scope.bindings.imports
        for node in scope_nodes(scope.node):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in imports:
                yield ImportedCall(node, imports[node.func.id], scope.function, scope.holder)


def imported_object(target: str, package: str) -> object | None:
    """The object the dotted import *target* names, when it is imported from under *package*; else None.

    Only a target under *package* is imported, so resolving a callee never imports a module
    the guard does not grade.
    """
    if not target.startswith(f"{package}."):
        return None
    module, _, name = target.rpartition(".")
    return getattr(importlib.import_module(module), name, None)


def constructed_classes(
    tree: ast.Module, relpath: str, function: str, *, package: str, method: str | None = None
) -> set[type]:
    """The classes imported from under *package* that the function named *function* constructs.

    A construction is a call whose callee resolves to such a class through the imports of the
    scope that makes the call (:func:`iter_imported_calls`, :func:`imported_object`), anywhere
    inside the function (:func:`inside_function`, which refuses a name no function has). The
    class's name in a comment or a string, a parameter of that name and a local rebinding of
    it construct nothing. With *method*, a construction counts only as the receiver of a call
    to that method: ``Repository(...).get_by_ids(...)``.
    """
    inside = inside_function(tree, function)
    receivers = (
        None
        if method is None
        else {
            id(call.func.value) for call in iter_call_expressions(tree, method) if isinstance(call.func, ast.Attribute)
        }
    )
    constructed: set[type] = set()
    for imported in iter_imported_calls(tree, relpath):
        if id(imported.call) in inside and (receivers is None or id(imported.call) in receivers):
            if isinstance(built := imported_object(imported.target, package), type):
                constructed.add(built)
    return constructed


def _class_reference(expr: ast.expr, references: Mapping[int, str]) -> str | None:
    """The mapped class *expr* is, through *references*: ``M`` or ``models.M``. A statement root,
    which :func:`orm_references` also maps, is a query on a class, not the class."""
    return references.get(id(expr)) if isinstance(expr, ast.Name | ast.Attribute) else None


def _mapped_column(expr: ast.expr, references: Mapping[int, str]) -> tuple[str, str] | None:
    """``(class, attribute)`` for ``M.attribute``, ``M`` a class reference (:func:`_class_reference`), else None."""
    if isinstance(expr, ast.Attribute) and (owner := _class_reference(expr.value, references)) is not None:
        return owner, expr.attr
    return None


class Query(NamedTuple):
    """One statement a scope builds, as :func:`iter_queries` reads it."""

    #: Where the statement starts (:func:`statement_root`).
    root: ast.Call
    #: The mapped class *root* addresses (:func:`statement_entity`), else None.
    entity: str | None
    #: Every chain call on *root*, outermost (latest) first: the chain's own, then those folded
    #: from the local name it starts at (:func:`fold_name`).
    calls: list[ast.Call]
    #: The calls in :data:`SELECT_FILTER_METHODS`, in the same order.
    filters: list[ast.Call]
    #: A read of the name the statement is folded from may see another statement (:class:`Fold`).
    opaque: bool
    #: The name of the function that holds the query's scope, which a row is keyed by, and its
    #: ``def`` (:class:`Scope`).
    function: str
    holder: ast.AST
    #: The module's :func:`orm_references`, the answer the readers take a class from.
    references: Mapping[int, str]


def _chain_statement(
    base: ast.expr, calls: list[ast.Call], view: QueryBindings, assigned: Mapping[str, list[ast.expr]]
) -> Fold | None:
    """The statement a chain of *calls* on *base* builds: on a statement root, the chain's own;
    on a local name, what the name holds where the chain reads it (:func:`fold_name`), with
    *calls* on top. Else None."""
    if (root := statement_root(base, view)) is not None:
        return Fold(root, calls, opaque=False)
    if isinstance(base, ast.Name):
        fold = fold_name(base.id, assigned, view, before=(base.lineno, base.col_offset))
        if fold is not None:
            return Fold(fold.root, calls + fold.calls, fold.opaque)
    return None


def _scope_statements(scope: ast.AST, view: QueryBindings) -> Iterator[Fold]:
    """Every statement *scope* builds, once; see :func:`iter_queries`."""
    assigned = scope_bindings(scope)
    folds = {name: fold for name in assigned if (fold := fold_name(name, assigned, view)) is not None}
    # A binding that starts or extends a fold's statement is read with the fold.
    read_by_a_fold = {
        id(value)
        for name, fold in folds.items()
        for value in assigned[name]
        if (statement := _chain_statement(*select_chain(value, SELECT_CHAIN_METHODS), view, assigned)) is not None
        and statement.root is fold.root
    }
    chains = [
        (node, *select_chain(node, SELECT_CHAIN_METHODS)) for node in scope_nodes(scope) if isinstance(node, ast.Call)
    ]
    walked_through = {id(part) for node, base, calls in chains for part in (base, *calls) if part is not node}
    yield from folds.values()
    for node, base, calls in chains:
        if id(node) in walked_through or id(node) in read_by_a_fold:
            continue
        if (statement := _chain_statement(base, calls, view, assigned)) is not None:
            yield statement


def iter_queries(tree: ast.Module, relpath: str) -> Iterator[Query]:
    """Every query each scope of *tree* builds (:func:`iter_scopes`), once.

    A query is an outermost chain (:func:`select_chain` over :data:`SELECT_CHAIN_METHODS`), so
    no part of a chain is read again on its own. It starts at a statement root
    (:func:`statement_root`), or at a local name whose statement :func:`fold_name` reads, and
    then its calls go on top of the fold's: ``session.scalars(stmt.where(...))`` is read with
    every filter ``stmt`` holds where the chain is written, and none it gains afterwards. A
    name the scope builds by plain assignment is one query on its whole fold, so
    ``stmt = select(M)`` and each later ``stmt = stmt.where(...)`` are read together and a
    binding the fold reads is not read again; a binding it does not read (a statement the
    name held before it was rebound) is a query of its own.
    """
    references = orm_references(tree, relpath)
    for scope in iter_scopes(tree, relpath):
        for statement in _scope_statements(scope.node, scope.bindings):
            yield Query(
                root=statement.root,
                entity=statement_entity(statement.root, scope.bindings),
                calls=statement.calls,
                filters=[call for call in statement.calls if call_callee_name(call) in SELECT_FILTER_METHODS],
                opaque=statement.opaque,
                function=scope.function,
                holder=scope.holder,
                references=references,
            )


def filter_by_entity(query: Query, call: ast.Call) -> str | None:
    """The mapped class the ``filter_by`` *call* (one of ``query.calls``) looks its keywords up on.

    ``Select._filter_by_zero`` over the calls made before it: the last ``join`` / ``outerjoin``
    / ``join_from`` target, else the first ``select_from``, else the class the root addresses
    (:attr:`Query.entity`). A target names its class only as a class reference (``M``,
    ``models.M``); a relationship (``M.tenant``), a statement or anything else is None:
    unresolved, never guessed.
    """
    select_from: ast.expr | None = None
    for earlier in query.calls[query.calls.index(call) + 1 :]:  # outermost first: the calls before it
        method, args = call_callee_name(earlier), earlier.args
        if method in SELECT_JOIN_METHODS:
            position = 1 if method == "join_from" else 0  # join_from(left, right)
            return _class_reference(args[position], query.references) if len(args) > position else None
        if method == "select_from" and args:
            select_from = args[0]
    return query.entity if select_from is None else _class_reference(select_from, query.references)


def filtered_columns(query: Query) -> frozenset[tuple[str, str]]:
    """``(class, column)`` for every column *query*'s filter stages compare to a value.

    Only a filter stage (:attr:`Query.filters`) filters rows; a join's ON clause does not. A
    ``filter_by`` keyword is a column of :func:`filter_by_entity`'s class. In a ``where`` or
    ``filter`` argument, ``M.col == value`` (either way round) and ``M.col.in_(...)`` are, ``M``
    a class reference (``M`` or ``models.M``, through :attr:`Query.references`). A comparison
    of two mapped attributes is a join condition and filters nothing, and no other operator
    (``!=``, ``<``, ``.is_(...)``) pins a column to a value.
    """
    columns: set[tuple[str, str]] = set()
    for call in query.filters:
        if call_callee_name(call) == "filter_by":
            if (entity := filter_by_entity(query, call)) is not None:
                columns.update((entity, keyword.arg) for keyword in call.keywords if keyword.arg)
            continue
        for node in (inner for arg in call.args for inner in ast.walk(arg)):
            if isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], ast.Eq):
                sides = [_mapped_column(side, query.references) for side in (node.left, *node.comparators)]
                if not all(sides):
                    columns.update(side for side in sides if side is not None)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "in_":
                if (column := _mapped_column(node.func.value, query.references)) is not None:
                    columns.add(column)
    return frozenset(columns)


def parse_sources(sources: dict[str, str]) -> tuple[dict[str, ast.Module], dict[str, list[str]]]:
    """Parse a {relpath: source} dict once, returning (trees, split lines).

    Unparseable modules are dropped from both, so a guard never has lines without
    a tree or the reverse.
    """
    trees: dict[str, ast.Module] = {}
    lines: dict[str, list[str]] = {}
    for relpath, text in sources.items():
        try:
            trees[relpath] = ast.parse(text, filename=relpath)
        except SyntaxError:
            continue
        lines[relpath] = text.splitlines()
    return trees, lines


def collect_visitor_violations(trees: dict[str, ast.Module], make_visitor: Callable[[str], Any]) -> list[Any]:
    """Run a FRESH visitor over every tree and concatenate its ``violations`` list.

    ``make_visitor(relpath)`` builds the per-module visitor; it must expose
    ``visit(tree)`` and a ``violations`` list. Every import-resolving guard needs
    this same loop, and a fresh visitor per module is the part that is easy to get
    wrong by hoisting it out and leaking state between modules.
    """
    found: list[Any] = []
    for relpath, tree in trees.items():
        visitor = make_visitor(relpath)
        visitor.visit(tree)
        found.extend(visitor.violations)
    return found


def read_source_roots(roots: Iterable[str]) -> dict[str, str]:
    """{repo-relative path: source} for every ``.py`` under *roots*."""
    sources: dict[str, str] = {}
    for root in roots:
        for path in sorted((REPO_ROOT / root).rglob("*.py")):
            if is_untracked_repo_file(path):
                continue
            sources[rel(path)] = path.read_text(encoding="utf-8")
    return sources


def structural_guard_marker_re(guard_name: str) -> re.Pattern[str]:
    """Regex for this repo's per-site opt-out comment, ``# structural-guard: <name> - <why>``.

    The reason is REQUIRED — a bare marker is an opt-out, not a justification. The
    marker is per-site rather than a central allowlist so the justification lives
    where the next reader needs it, and so no shared list has to grow to admit a
    legitimate case. It uses ``# structural-guard:`` rather than ``# noqa:``, which
    ruff parses as a rule-code list and warns about.
    """
    return re.compile(re.escape(f"structural-guard: {guard_name}") + r"\s*[-—:]\s*\S+")


def _base_expr_is_tenant(node: ast.expr) -> bool:
    """True when *node* is a tenant reference (``tenant``, ``self.tenant``, ``ctx.tenant``, …)."""
    if isinstance(node, ast.Name) and node.id == "tenant":
        return True
    return isinstance(node, ast.Attribute) and node.attr == "tenant"


def assert_detector_catches_ast_snippets(
    find_lineno_violations: Callable[[ast.Module], list[int]],
    *,
    snippets: dict[str, str],
) -> None:
    """Fail if an inline known-bad snippet is not flagged by the detector."""
    missed: list[str] = []
    for label, source in snippets.items():
        tree = ast.parse(source, filename=f"<known-bad:{label}>")
        if not find_lineno_violations(tree):
            missed.append(label)
    assert not missed, "Detector missed known-bad snippet(s):\n" + "\n".join(f"  {s}" for s in missed)


def find_tenant_config_violations(tree: ast.Module) -> list[int]:
    """Return line numbers of tenant.config / tenant['config'] access patterns."""
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "config" and _base_expr_is_tenant(node.value):
            lines.append(node.lineno)
        elif isinstance(node, ast.Subscript) and _base_expr_is_tenant(node.value):
            sl = node.slice
            if isinstance(sl, ast.Constant) and sl.value == "config":
                lines.append(node.lineno)
    return lines


def find_plain_json_column_violations(tree: ast.Module) -> list[int]:
    """Return line numbers of mapped_column/Column calls using plain JSON."""
    lines: list[int] = []
    for call in iter_call_expressions(tree):
        func_name: str | None = None
        if isinstance(call.func, ast.Name):
            func_name = call.func.id
        elif isinstance(call.func, ast.Attribute):
            func_name = call.func.attr
        if func_name not in {"Column", "mapped_column"} or not call.args:
            continue
        first_arg = call.args[0]
        uses_plain_json = (isinstance(first_arg, ast.Name) and first_arg.id == "JSON") or (
            isinstance(first_arg, ast.Attribute) and first_arg.attr == "JSON"
        )
        if uses_plain_json:
            lines.append(call.lineno)
    return lines


_FS_MUTATING_CALLS: frozenset[str] = frozenset(
    {
        "mkdir",
        "makedirs",
        "touch",
        "open",
        "write_text",
        "write_bytes",
        "unlink",
        "rmtree",
        "remove",
        "rename",
        "replace",
        "copy",
        "copyfile",
        "chmod",
        "symlink_to",
        "FileHandler",
        "RotatingFileHandler",
        "TimedRotatingFileHandler",
        "WatchedFileHandler",
        "NamedTemporaryFile",
        "mkstemp",
        "mkdtemp",
    }
)


def _is_main_guard(node: ast.AST) -> bool:
    """True for ``if __name__ == "__main__":`` — a block that never runs on import.

    Both operand orders, and ``==``/``!=`` distinguished: ``if __name__ !=
    "__main__":`` DOES run on import and must not be treated as a script guard.
    """
    if not isinstance(node, ast.If):
        return False
    test = node.test
    if not isinstance(test, ast.Compare) or len(test.comparators) != 1 or len(test.ops) != 1:
        return False
    if not isinstance(test.ops[0], ast.Eq):
        return False
    left, right = test.left, test.comparators[0]
    for name_node, const_node in ((left, right), (right, left)):
        if (
            isinstance(name_node, ast.Name)
            and name_node.id == "__name__"
            and isinstance(const_node, ast.Constant)
            and const_node.value == "__main__"
        ):
            return True
    return False


# Statement fields whose contents execute in the ENCLOSING scope at import time.
# ``ast.Match`` keeps its branches under ``cases``, not ``body``.
_IMPORT_TIME_BODY_FIELDS = ("body", "orelse", "finalbody", "handlers", "cases")


def iter_import_time_statements(tree: ast.Module) -> Iterator[ast.stmt]:
    """Yield statements that EXECUTE when the module is imported.

    Descends through module-level control flow (if/try/with/for/match) because
    those bodies do run on import, and INTO class bodies, which run on import
    too -- a class-level ``handler = logging.FileHandler(...)`` is exactly the
    defect this exists to catch, and skipping ``ClassDef`` made it invisible.

    Function bodies are deferred to call time and are not yielded. Their
    ``decorator_list`` and default arguments are, because both are evaluated at
    ``def`` time -- i.e. at import.
    """
    stack: list[ast.stmt] = list(tree.body)
    while stack:
        node = stack.pop()
        if _is_main_guard(node):
            continue
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            # The `def` statement itself runs at import: decorators are called
            # and defaults are evaluated. The body is not. Yielding the node
            # would drag the body in via `iter_statement_scoped_nodes`, so hand
            # back only the two parts that execute, wrapped as expressions.
            yield from _synthetic_expressions(node.decorator_list)
            yield from _synthetic_expressions(_default_expressions(node))
            continue
        yield node
        if isinstance(node, ast.ClassDef):
            # A class body executes at import; its decorators do too.
            yield from _synthetic_expressions(node.decorator_list)
        for field in _IMPORT_TIME_BODY_FIELDS:
            stack.extend(getattr(node, field, []) or [])


def _default_expressions(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.expr]:
    """Default-argument expressions, which are evaluated once at ``def`` time."""
    args = node.args
    return [d for d in (*args.defaults, *args.kw_defaults) if d is not None]


def _synthetic_expressions(exprs: list[ast.expr]) -> Iterator[ast.stmt]:
    """Wrap bare expressions as ``Expr`` statements so callers can treat them alike."""
    for expr in exprs:
        stmt = ast.Expr(value=expr)
        stmt.lineno = expr.lineno
        stmt.col_offset = expr.col_offset
        yield stmt


# Expression nodes whose contents are DEFERRED, not run where they are written.
# A `lambda: os.makedirs(...)` or a generator expression at module level builds
# an object; nothing inside it has run yet.
_DEFERRED_EXPR_NODES = (ast.Lambda, ast.GeneratorExp)


def iter_statement_scoped_nodes(stmt: ast.stmt, *, skip_deferred: bool = False) -> Iterator[ast.AST]:
    """Yield the nodes of *stmt* WITHOUT descending into nested statements.

    ``ast.walk`` on a compound statement swallows its whole body, which silently
    unions everything a function does into one "statement". Callers want the
    header only -- ``If.test``, ``Return.value``, the right-hand side of an
    assignment -- so that, for example, two unrelated queries in one ``if``
    block cannot compose a filter-key tuple neither of them checks.

    ``skip_deferred`` additionally stops at lambda bodies and generator
    expressions. They are BUILT where they are written but RUN somewhere else,
    so a guard reasoning about what executes here (``find_import_time_fs_io_violations``)
    must not count them, while a reading of what the statement lexically contains
    must. Off by default: skipping is the narrower, execution-semantics reading,
    and only the caller that needs it asks for it.
    """
    stack: list[ast.AST] = [stmt]
    while stack:
        node = stack.pop()
        yield node
        if skip_deferred and isinstance(node, _DEFERRED_EXPR_NODES):
            continue
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, ast.stmt):
                stack.append(child)


def call_callee_name(call: ast.Call) -> str | None:
    """The bare name being called: ``x.foo()`` -> ``"foo"``, ``foo()`` -> ``"foo"``.

    ``None`` for a callee that is neither -- a subscript, a call result, a
    lambda. The canonical form: this idiom was hand-rolled at 15 sites across
    13 files in three mutually inconsistent spellings, none of which R0801 sees
    (they are 1-3 line clones, under `min-similarity-lines=6`). Migrating the
    other sites is tracked separately.
    """
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def find_import_time_fs_io_violations(tree: ast.Module) -> list[int]:
    """Return line numbers of filesystem I/O performed at MODULE IMPORT time.

    Import-time filesystem I/O makes a module's importability depend on the
    working directory and uid of whoever imports it -- neither of which the
    module chooses. It once took out every pytest suite at COLLECTION when two
    containers sharing a bind mount raced to create ``logs/audit.log``.
    """
    lines: list[int] = []
    for stmt in iter_import_time_statements(tree):
        for node in iter_statement_scoped_nodes(stmt, skip_deferred=True):
            if isinstance(node, ast.Call) and call_callee_name(node) in _FS_MUTATING_CALLS:
                lines.append(node.lineno)
    return sorted(lines)


def iter_call_expressions(tree: ast.AST, name: str | None = None) -> Iterator[ast.Call]:
    """Yield Call nodes, optionally filtered by callable name."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if name is None:
            yield node
            continue
        f = node.func
        if isinstance(f, ast.Name) and f.id == name:
            yield node
        elif isinstance(f, ast.Attribute) and f.attr == name:
            yield node


def called_function_names(node: ast.AST) -> set[str]:
    """Every function name called anywhere inside *node*, bare or dotted.

    ``foo()`` contributes ``"foo"`` and ``obj.foo()`` contributes ``"foo"`` — the
    ATTRIBUTE, not the receiver — because guards using this ask "was this policy
    consulted?", and the same policy is reached both as a bare import and as a
    classmethod on its owner.

    Built on :func:`iter_call_expressions` rather than its own ``ast.walk``: two
    guards independently grew this loop, which is what
    ``test_architecture_no_handrolled_call_walk`` exists to prevent.
    """
    names: set[str] = set()
    for call in iter_call_expressions(node):
        func = call.func
        if isinstance(func, ast.Name):
            names.add(func.id)
        elif isinstance(func, ast.Attribute):
            names.add(func.attr)
    return names


class SelectCall(NamedTuple):
    """One query :func:`extract_select_calls` finds in a function."""

    #: The mapped class the query addresses (:attr:`Query.entity`).
    model: str
    #: The query's filter stages pin that class's ``tenant_id`` to a value (:func:`filtered_columns`).
    has_tenant_filter: bool
    #: The line the statement starts on.
    lineno: int


def extract_select_calls(
    source_path: Path,
    func_name: str,
    *,
    models: Iterable[str],
    class_name: str | None = None,
) -> list[SelectCall]:
    """The queries a function or method builds on *models*, one per :func:`iter_queries` record.

    Args:
        source_path: Absolute path to the Python source file.
        func_name: Function or method name to scan; a query anywhere inside it counts, in a
            nested ``def`` too (:func:`inside_function`, which raises when the file holds no
            function of that name).
        models: The mapped classes to report, by name, checked by :func:`mapped`.
        class_name: If set, look for the method inside this class only.

    A query is a ``select(...)`` or a legacy ``<session>.query(...)`` whose class resolves by
    import, so ``select(DBCreative.creative_id)`` is ``"Creative"``.
    """
    wanted = mapped(*models)

    def select_calls(tree: ast.Module, relpath: str) -> list[SelectCall]:
        inside = inside_function(tree, func_name, class_name=class_name)
        return [
            SelectCall(query.entity, (query.entity, "tenant_id") in filtered_columns(query), query.root.lineno)
            for query in iter_queries(tree, relpath)
            if query.entity in wanted and id(query.root) in inside
        ]

    return scan_rows([source_path], select_calls)


def raw_select_rows(tree: ast.Module, relpath: str, models: frozenset[str]) -> Iterator[tuple[str, str, str, int]]:
    """``(relpath, function, model, lineno)`` for each class in *models* a function selects raw.

    One row per function and model, at the function's first raw ``select(...)`` on that
    model: a function that selects two models is two rows, so an exemption names the models
    it covers and a third is a new row. The function is the one that holds the call
    (:func:`iter_scopes`): a call in a nested ``def`` counts for that ``def`` alone, one in a
    lambda or comprehension for the function around it, code outside every ``def`` for
    ``<module>``, and two functions of one name are two rows.

    The entity is :func:`select_entity`'s: ``select`` must be SQLAlchemy's and the model a
    mapped class by import, both as the call's own scope sees them (an alias hid four raw
    selects until #2128; a Pydantic namesake, or a parameter named ``select``, is not graded
    -- there is no fallback to the spelling). A column projection addresses its model.
    """
    reported: set[tuple[int, str]] = set()
    for scope in iter_scopes(tree, relpath):
        for node in scope_nodes(scope.node):
            if isinstance(node, ast.Call) and (model := select_entity(node, scope.bindings)) in models:
                if (id(scope.holder), model) not in reported:
                    reported.add((id(scope.holder), model))
                    yield relpath, scope.function, model, node.lineno


#: The repositories package: the one place under ``src/`` an ORM query on a mapped class is written.
REPOSITORIES_DIR = "src/core/database/repositories/"

#: The session and bootstrap modules, which query below the repositories.
INFRASTRUCTURE_FILES = frozenset({"src/core/database/database_session.py"})


def in_data_access_layer(relpath: str) -> bool:
    """Whether the module at *relpath* is one that may write a raw ``select`` on a mapped class.

    The one statement of that boundary: the raw-select ban skips these modules, and a guard
    about what they select among themselves scans exactly them.
    """
    return relpath.startswith(REPOSITORIES_DIR) or relpath in INFRASTRUCTURE_FILES


def find_raw_select_violations(
    *, skip: Callable[[str], bool], models: Iterable[str]
) -> list[tuple[str, str, str, int]]:
    """:func:`raw_select_rows` for *models* (checked by :func:`mapped`) over every module under
    ``src/`` that ``skip(relpath)`` does not name (:func:`scan_rows`)."""
    wanted = mapped(*models)
    return scan_rows([repo_root() / "src"], lambda tree, relpath: raw_select_rows(tree, relpath, wanted), skip=skip)


def iter_architecture_guard_trees(
    *,
    exempt: Iterable[Path] | None = None,
) -> Iterator[tuple[ast.Module, Path]]:
    """Yield ``(parsed_tree, repo_relative_path)`` for each ``test_architecture_*.py`` module."""
    repo = repo_root()
    skip = set(exempt or ())
    for path in sorted((repo / "tests").glob("*/test_architecture_*.py")):
        rel = path.relative_to(repo)
        if rel in skip:
            continue
        tree = safe_parse(path)
        if tree is None:
            continue
        yield tree, rel


# ---------------------------------------------------------------------------
# File iteration
# ---------------------------------------------------------------------------


def src_python_files(repo: Path) -> tuple[Path, ...]:
    """Every .py file under src/, and never zero of them.

    There is no exclusion. ``src/vendor/`` held a verbatim copy of the SDK's URL
    canonicalizer, carried because the then-pinned adcp 6.6.0 failed 14 of the 37
    published canonicalization vectors. The pin is now 9.0.0b1, which passes all 37
    (measured), so the copy is gone and with it the one region of ``src/`` the
    architecture guards did not grade.

    IT REFUSES AN EMPTY SCAN, and that is the whole reason it is not a generator
    any more. THIRTY-TWO call sites across the architecture guards consume this,
    and every one of them sweeps for a violation and asserts there are none — so a
    scan that finds no files makes all thirty-two PASS. Not a skip, not a moved
    item count: a clean green pass that neither a per-nodeid delta nor a
    reconciled total can see, because every item still runs and still passes.

    Measured (salesagent-kdkbo): 341 files at a correct ``repo``, 0 and no error at
    a wrong one. A ``repo_root()`` that resolved wrong, or ``src/`` renamed, would
    switch the whole guard layer off silently. The sibling precedent is
    ``tests/unit/_storyboard_guard_env.py``'s Finding 12 — ``ADCP_HOME=/nonexistent``
    once gave "670 passed, 25 skipped, exit 0" with twenty-five guards switched off —
    and its answer is the one applied here: a MISCONFIGURED instrument must fail,
    where only a genuinely unprovisioned one may opt out.

    Returning a tuple rather than yielding is deliberate. A generator could only
    discover emptiness at exhaustion, so the refusal would land at the end of
    whatever loop consumed it, attributed to that caller; and a generator created
    and never consumed would not check at all. Checked at the call, the refusal
    names the real fault. No caller uses generator semantics — verified across all
    32 sites, every one is plain iteration.
    """
    files = tuple((repo / "src").rglob("*.py"))
    assert files, (
        f"src_python_files({repo}) found no .py files under {repo / 'src'}. "
        "Every architecture guard reached through this helper sweeps for violations and asserts "
        "there are none, so an empty scan makes all 32 of them pass green with nothing graded "
        "(salesagent-kdkbo). This is a misconfigured instrument, not a clean tree: check that "
        "repo_root() resolves to the repository and that src/ exists under it."
    )
    return files


def iter_workflow_files(repo: Path) -> Iterator[Path]:
    """.yml and .yaml files in .github/workflows/."""
    wf_dir = repo / ".github" / "workflows"
    if not wf_dir.exists():
        return
    yield from sorted([*wf_dir.glob("*.yml"), *wf_dir.glob("*.yaml")])


# Dirs the filesystem fallback prunes — VCS internals plus build/cache artifacts
# that ``git ls-files`` never reports. In a clean checkout this mirrors the ignored
# set closely enough that the fallback matches the tracked set. ``.github`` is
# intentionally NOT excluded: the version-anchor guards scan ``.github/workflows/``.
@functools.lru_cache(maxsize=1)
def _tracked_repo_files() -> frozenset[Path]:
    """Every tracked file in the repo. Cached: ~150 guards ask, each ask is a subprocess."""
    return frozenset(iter_git_tracked_files(REPO_ROOT))


def is_untracked_repo_file(path: Path) -> bool:
    """Is *path* inside this repo but not tracked by git?

    This is the question every filesystem walk here needs, and "our source" has exactly
    one correct definition: what git tracks. The walks used to ``rglob`` and prune
    ``__pycache__``, so their population was whatever happened to be ON DISK -- which is
    not the same set on a developer's machine and on the CI box. The gap was not
    theoretical: the storyboard tox env runs ``npm ci`` inside
    ``tests/storyboard/runner/``, that directory is not gitignored, and npm ships Python
    inside it. A guard scanning ``tests/`` therefore read third-party sources on the box
    and none locally -- passing where it was written and failing where it was graded, for
    a reason in neither the guard nor the code it grades.

    Deciding by tracked-ness rather than by a denylist of build directories is the point.
    A denylist only approximates the answer and goes stale the first time a tool invents a
    new cache dir; nothing untracked can enter the tracked set, so ``node_modules``,
    ``.tox``, ``.venv`` and a CI runner's dropped artifacts are all excluded by
    construction. :data:`_FALLBACK_PRUNE_DIRS` keeps its one legitimate caller, the
    git-unreachable fallback inside :func:`iter_git_tracked_files`, which warns when it
    degrades.

    A path OUTSIDE the repo is never "untracked" by this rule: the helpers here take
    arbitrary ``scan_dirs``, and the contract suite exercises them against synthetic trees
    under ``tmp_path``, which is what makes the detectors falsifiable at all. For those the
    caller's directory is the whole universe and git has no opinion.
    """
    if not path.is_relative_to(REPO_ROOT):
        return False
    return path not in _tracked_repo_files()


_FALLBACK_PRUNE_DIRS = frozenset(
    {
        ".claude",
        ".git",
        ".venv",
        "venv",
        ".tox",
        "__pycache__",
        "node_modules",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "htmlcov",
        "test-results",
        ".agent-index",
        ".beads",
        "audit_logs",
        "logs",
        ".cache",
        ".eggs",
        "build",
        "dist",
        ".idea",
        ".vscode",
    }
)


def iter_git_tracked_files(repo: Path) -> Iterator[Path]:
    """Yield git-tracked files that exist on disk (hermetic; ignores untracked local files).

    Falls back to a filesystem walk when ``git ls-files`` cannot run — notably when a
    git worktree is bind-mounted into a container at a path that breaks the worktree's
    absolute ``.git`` back-references (``run_all_tests.sh`` mounts ``.:/app``; in a
    worktree ``/app/.git`` is a pointer FILE to a gitdir outside the mount, so git
    errors with "not a git repository"). The source files are all present in the bind
    mount; only git's metadata is unreachable. Without the fallback every git-dependent
    architecture guard hard-errors in that runner (and is silently never exercised
    there). The fallback prunes the usual VCS/build/cache dirs so, in a clean checkout,
    it matches the tracked set. On any host with a working git the fallback never
    triggers — hermetic behavior there is unchanged.
    """
    try:
        output = subprocess.check_output(["git", "ls-files"], cwd=repo, text=True, stderr=subprocess.DEVNULL)
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        # Loud fallback: guard verdicts computed from a filesystem walk are only
        # as hermetic as the prune set, so surface the degradation in test output.
        warnings.warn(
            f"iter_git_tracked_files: 'git ls-files' failed in {repo} "
            f"({exc.__class__.__name__}: {exc}); falling back to a pruned filesystem "
            "walk — untracked files outside _FALLBACK_PRUNE_DIRS can affect guard scans",
            RuntimeWarning,
            stacklevel=2,
        )
        yield from _iter_files_fallback(repo)
        return
    for line in output.splitlines():
        if not line.strip():
            continue
        path = repo / line
        if path.is_file():
            yield path


def _iter_files_fallback(repo: Path) -> Iterator[Path]:
    """Deterministic filesystem walk mirroring git-tracked enumeration when git is unavailable."""
    for dirpath, dirnames, filenames in os.walk(repo):
        dirnames[:] = sorted(d for d in dirnames if d not in _FALLBACK_PRUNE_DIRS)
        base = Path(dirpath)
        for name in sorted(filenames):
            # In a worktree ``.git`` is a pointer FILE (not a dir), so the dir
            # filter above misses it; skip it (and any prune-named file) here.
            if name in _FALLBACK_PRUNE_DIRS:
                continue
            path = base / name
            if path.is_file():
                yield path


# ---------------------------------------------------------------------------
# Cross-surface version-anchor extractors (D24 + PR 5)
# ---------------------------------------------------------------------------

# Patterns intentionally permissive: surfaces use varied formats. Each returns
# a normalized version string ("3.12", "17", "0.11.7") via the first capture group.
# ``anchor_kind`` labels the surface for ADR-008 exemptions. Each string mirrors
# the config key on that surface (hyphens in TOML/YAML, underscores in ini —
# e.g. ``requires-python`` vs ``python_version``).

_DOCKERFILE_PYTHON_VERSION_PATTERN = r"^\s*ARG\s+PYTHON_VERSION=([0-9]+(?:\.[0-9]+)*)"

_PY_VERSION_PATTERNS: list[tuple[str, str, str]] = [
    # Dockerfile — templated builds: `ARG PYTHON_VERSION=3.12`
    (_DOCKERFILE_PYTHON_VERSION_PATTERN, "Dockerfile", "dockerfile-arg"),
    # Dockerfile / Dockerfile.* — literal `FROM python:3.12-slim` (legacy)
    (r"^\s*FROM\s+python:([0-9]+(?:\.[0-9]+)*)", "Dockerfile", "dockerfile-from"),
    # pyproject.toml — `target-version = "py312"` (black/ruff)
    (
        r'^\s*target-version\s*=\s*["\']py([0-9]{2,3})["\']',
        "pyproject.toml",
        "target-version",
    ),
    # pyproject.toml — `python_version = "3.12"` (mypy section)
    (
        r'^\s*python_version\s*=\s*["\']?([0-9]+\.[0-9]+)',
        "pyproject.toml",
        "python_version",
    ),
    # pyproject.toml — `requires-python = ">=3.12"`
    (
        r'^\s*requires-python\s*=\s*["\']>=\s*([0-9]+\.[0-9]+)',
        "pyproject.toml",
        "requires-python",
    ),
    # mypy.ini — `python_version = 3.12`
    (r"^\s*python_version\s*=\s*([0-9]+\.[0-9]+)", "mypy.ini", "python_version"),
    # .python-version — bare version string
    (
        r"^\s*([0-9]+\.[0-9]+(?:\.[0-9]+)?)\s*$",
        ".python-version",
        "python-version-file",
    ),
    # tox.ini — `basepython = python3.12`
    (r"^\s*basepython\s*=\s*python([0-9]+\.[0-9]+)", "tox.ini", "basepython"),
    # .github/workflows/*.yml + actions/*/action.yml — `python-version: '3.12'`
    (
        r"^\s*python-version:\s*['\"]?([0-9]+\.[0-9]+)",
        ".yml",
        "workflow-python-version",
    ),
    (
        r"^\s*python-version:\s*['\"]?([0-9]+\.[0-9]+)",
        ".yaml",
        "workflow-python-version",
    ),
]

_UV_VERSION_FILE_RE = re.compile(r"^\s*([\d.]+)\s*$", re.MULTILINE)
_DOCKERFILE_UV_VERSION_RE = re.compile(r"ARG UV_VERSION=([\d.]+)")
_PYTHON_VERSION_FILE_RE = re.compile(r"^\s*([0-9]+\.[0-9]+)", re.MULTILINE)
_DOCKERFILE_PYTHON_VERSION_RE = re.compile(_DOCKERFILE_PYTHON_VERSION_PATTERN, re.MULTILINE)
_DOCKERFILE_UV_IMAGE_DIGEST_RE = re.compile(
    r"^\s*ARG\s+UV_IMAGE_DIGEST=sha256:[a-f0-9]{64}\s*$",
    re.MULTILINE,
)
_DOCKERFILE_PYTHON_BASE_DIGEST_RE = re.compile(
    r"^\s*ARG\s+PYTHON_BASE_DIGEST=sha256:[a-f0-9]{64}\s*$",
    re.MULTILINE,
)

_PYTHON_ANCHOR_NAMES = frozenset({"pyproject.toml", "mypy.ini", "tox.ini", ".python-version"})


def uv_version_pattern_map() -> dict[str, str]:
    """Path-suffix → regex map for ``assert_anchor_consistency`` on uv version anchors."""
    return {
        ".uv-version": _UV_VERSION_FILE_RE.pattern,
        "Dockerfile": _DOCKERFILE_UV_VERSION_RE.pattern,
    }


def python_version_pattern_map() -> dict[str, str]:
    """Path-suffix → regex map for ``assert_anchor_consistency`` on Python version anchors."""
    return {
        ".python-version": _PYTHON_VERSION_FILE_RE.pattern,
        "Dockerfile": _DOCKERFILE_PYTHON_VERSION_RE.pattern,
    }


def _github_yaml_candidate(path: Path, repo: Path) -> bool:
    rel_path = rel(path, repo)
    return path.suffix in {".yml", ".yaml"} and (
        rel_path.startswith(".github/workflows/") or rel_path.startswith(".github/actions/")
    )


def _python_anchor_candidate(path: Path, repo: Path) -> bool:
    rel_path = rel(path, repo)
    if path.name.startswith("Dockerfile"):
        return True
    if path.name in _PYTHON_ANCHOR_NAMES:
        return True
    if path.suffix in {".yml", ".yaml"} and rel_path.startswith(".github/workflows/"):
        return True
    return path.name in {"action.yml", "action.yaml"} and rel_path.startswith(".github/actions/")


def _normalize_py_target_version(version: str) -> str:
    """Normalize ruff/black ``py312`` capture groups to ``3.12``."""
    if len(version) == 3:
        return f"{version[0]}.{version[1:]}"
    if len(version) == 2:
        return f"{version[0]}.{version[1]}"
    return version


def extract_python_version_anchors(path: Path, text: str) -> list[tuple[str, str]]:
    """Extract (version, anchor_kind) tuples from *text* using the live python anchor patterns."""
    anchors: list[tuple[str, str]] = []
    for pattern, suffix_hint, anchor_kind in _PY_VERSION_PATTERNS:
        if not str(path).endswith(suffix_hint):
            continue
        for match in re.finditer(pattern, text, flags=re.MULTILINE):
            version = match.group(1)
            if anchor_kind == "target-version":
                version = _normalize_py_target_version(version)
            anchors.append((version, anchor_kind))
    return anchors


def iter_python_version_anchors(repo: Path) -> Iterator[tuple[Path, str, str]]:
    """Yield (file_path, version_string) for every Python version anchor across repo surfaces.

    Surfaces scanned: Dockerfile / Dockerfile.*, pyproject.toml (target-version, python_version,
    requires-python), .python-version, mypy.ini, tox.ini, .github/workflows/*.yml,
    .github/actions/*/action.yml. Returns one tuple per match (a file may have multiple).

    Uses ``git ls-files`` so untracked local files cannot affect the guard verdict.
    """
    for path in iter_git_tracked_files(repo):
        if not _python_anchor_candidate(path, repo):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for version, anchor_kind in extract_python_version_anchors(path, text):
            yield path, version, anchor_kind


# Anchored postgres image refs only — must not match bare prose image refs in sentences.
_PG_IMAGE_REF_PREFIXES: tuple[str, ...] = (
    r"^\s*FROM\s+postgres:",
    r"^\s+image:\s+postgres:",
    r"^\s+postgres:",  # docker run image argument (e.g. creative-agent-stack.sh)
    r'PG_IMAGE=["\']postgres:',
    r"`postgres:",
    r'["\']postgres:',
)
_PG_IMAGE_REF_PATTERN = (
    r"(?:" + "|".join(_PG_IMAGE_REF_PREFIXES) + r")([0-9]{1,2}(?:\.[0-9]+)?(?:-[a-z0-9.]+)?)(?![0-9])"
)
_PG_IMAGE_LITERAL = re.compile(_PG_IMAGE_REF_PATTERN, re.MULTILINE)
_PG_TAG_PATTERN = _PG_IMAGE_REF_PATTERN

# ADR-008: ruff target-version pinned to py312 (runtime .python-version is 3.12).
_ADR_008_TARGET_VERSION = "3.12"


def postgres_image_ref(tag: str) -> str:
    """Build a postgres image ref without a literal ``postgres:`` in source (avoids guard self-scan)."""
    return f"{'postgres'}:{tag}"


_PG_SCAN_SUFFIXES = frozenset({".py", ".yml", ".yaml", ".md", ".sh", ".toml", ".ini", ".txt", ".mdc"})


def postgres_tag_pattern_map() -> dict[str, str]:
    """Path-suffix → regex map for ``assert_anchor_consistency`` on postgres image tags."""
    mapping = dict.fromkeys(_PG_SCAN_SUFFIXES, _PG_TAG_PATTERN)
    mapping["Dockerfile"] = _PG_TAG_PATTERN
    mapping["compose.yaml"] = _PG_TAG_PATTERN
    return mapping


def _postgres_scan_candidate(path: Path) -> bool:
    return (
        path.name.startswith("Dockerfile")
        or path.suffix in _PG_SCAN_SUFFIXES
        or path.name in {"compose.yaml", "Dockerfile"}
    )


_FULL_SHA = re.compile(r"[0-9a-f]{40}")
_INSTALL_UV_ACTION = ".github/actions/_install-uv/action.yml"
_HARDCODED_UV_VERSION_ENV_RE = re.compile(r'^\s*UV_VERSION:\s*["\']')
_HARDCODED_PYTHON_VERSION_RE = re.compile(r"python-version:\s*['\"]?[0-9]")


def extract_dockerfile_python_version(text: str) -> str | None:
    """Extract Python version from templated Dockerfile ``ARG PYTHON_VERSION=…`` line."""
    match = _DOCKERFILE_PYTHON_VERSION_RE.search(text)
    return match.group(1) if match else None


def _pins_by_file(pins: Iterable[tuple[Path, str]], repo: Path | None = None) -> dict[str, set[str]]:
    by_file: dict[str, set[str]] = {}
    for path, ref in pins:
        key = rel(path, repo) if repo else path.as_posix()
        by_file.setdefault(key, set()).add(ref)
    return by_file


def _render_pins(by_file: dict[str, set[str]]) -> str:
    return "\n".join(f"  {path}: {sorted(refs)}" for path, refs in sorted(by_file.items()))


def assert_single_sha_pin(pins: Iterable[tuple[Path, str]], action: str) -> None:
    """Assert every ``(path, ref)`` pin of *action* is a full commit SHA, and that all are the same SHA."""
    by_file = _pins_by_file(pins)
    if not by_file:
        raise AssertionError(f"non-vacuity: no {action} references found")
    not_sha = {path: refs for path, refs in by_file.items() if any(not _FULL_SHA.fullmatch(ref) for ref in refs)}
    if not_sha:
        raise AssertionError(f"{action} must be pinned to a full commit SHA:\n{_render_pins(not_sha)}")
    if len(set().union(*by_file.values())) > 1:
        raise AssertionError(f"{action} is pinned to different SHAs:\n{_render_pins(by_file)}")


def assert_setup_uv_single_pinned_source(pins: Iterable[tuple[Path, str]], repo: Path) -> None:
    """Assert ``astral-sh/setup-uv`` is referenced from one composite action file and nowhere else.

    The pin itself (full SHA, one value) is ``assert_single_sha_pin``'s rule, which
    ``test_action_pinned_to_one_full_sha`` applies to setup-uv.
    """
    by_file = _pins_by_file(pins, repo)
    if set(by_file) != {_INSTALL_UV_ACTION}:
        raise AssertionError(
            f"astral-sh/setup-uv must be referenced only from {_INSTALL_UV_ACTION} — found pins in:\n"
            + (_render_pins(by_file) or "  (none)")
        )


def iter_action_pins(repo: Path, action: str) -> Iterator[tuple[Path, str]]:
    """Yield ``(file_path, ref)`` for every ``<action>@<ref>`` in a git-tracked YAML file.

    *ref* is whatever follows ``@``, a SHA or a tag, so a tag ref is reported rather than skipped.
    """
    pattern = re.compile(rf"(?<![\w./-]){re.escape(action)}@([^\s'\"]+)")
    for path in iter_git_tracked_files(repo):
        if path.suffix not in {".yml", ".yaml"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for m in pattern.finditer(text):
            yield path, m.group(1)


def _iter_hardcoded_yaml_anchor(
    repo: Path,
    line_regex: re.Pattern[str],
    *,
    skip_substr: str | None = None,
) -> Iterator[tuple[Path, int, str]]:
    """Yield workflow/action lines matching *line_regex* under ``.github/workflows`` and ``actions``."""
    for path in iter_git_tracked_files(repo):
        if not _github_yaml_candidate(path, repo):
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        for lineno, line in enumerate(lines, 1):
            stripped = line.strip()
            if skip_substr and skip_substr in stripped:
                continue
            if line_regex.search(stripped):
                yield path, lineno, stripped


def iter_hardcoded_uv_version_env(repo: Path) -> Iterator[tuple[Path, int, str]]:
    """Yield workflow/action lines that hardcode ``UV_VERSION: "..."`` instead of reading ``.uv-version``."""
    yield from _iter_hardcoded_yaml_anchor(repo, _HARDCODED_UV_VERSION_ENV_RE)


def iter_hardcoded_python_version_yaml(repo: Path) -> Iterator[tuple[Path, int, str]]:
    """Yield workflow/action lines that hardcode ``python-version:`` instead of ``python-version-file``."""
    yield from _iter_hardcoded_yaml_anchor(
        repo,
        _HARDCODED_PYTHON_VERSION_RE,
        skip_substr="python-version-file",
    )


def assert_adr008_target_version_pinned(anchors: Iterable[tuple[Path, str, str]], repo: Path) -> None:
    """Assert ADR-008 ruff ``target-version`` stays exactly py312 (normalized ``3.12``)."""
    target_versions = [version for _, version, anchor_kind in anchors if anchor_kind == "target-version"]
    if not target_versions:
        raise AssertionError("non-vacuity: pyproject.toml target-version anchor must be scanned")
    drift = [
        f"{rel(path, repo)}: {version}"
        for path, version, anchor_kind in anchors
        if anchor_kind == "target-version" and version != _ADR_008_TARGET_VERSION
    ]
    if drift:
        raise AssertionError(
            f"ADR-008 target-version must stay py312 ({_ADR_008_TARGET_VERSION!r}):\n"
            + "\n".join(f"  {item}" for item in drift)
        )


def assert_dockerfile_digest_args_present(text: str) -> None:
    """Assert Dockerfile declares digest ARGs with ``sha256:<64-hex>`` shape.

    Verifies presence and format only — not that the digest matches the pinned
    ``PYTHON_VERSION`` / ``UV_VERSION`` tags.
    """
    missing: list[str] = []
    if not _DOCKERFILE_UV_IMAGE_DIGEST_RE.search(text):
        missing.append("ARG UV_IMAGE_DIGEST=sha256:<64-hex>")
    if not _DOCKERFILE_PYTHON_BASE_DIGEST_RE.search(text):
        missing.append("ARG PYTHON_BASE_DIGEST=sha256:<64-hex>")
    if missing:
        raise AssertionError("Dockerfile missing digest ARG pins:\n" + "\n".join(f"  {item}" for item in missing))


def extract_postgres_image_refs(path: Path, text: str) -> list[str]:
    """Extract postgres image tags from *text* using the live anchored detector."""
    return [m.group(1) for m in _PG_IMAGE_LITERAL.finditer(text)]


def iter_postgres_image_refs(repo: Path) -> Iterator[tuple[Path, str]]:
    """Yield (file_path, image_tag) for every ``postgres:`` literal in git-tracked text surfaces.

    Uses ``git ls-files`` so untracked local files (e.g. ``.claude/`` notes) cannot
    affect the guard verdict.
    """
    for path in iter_git_tracked_files(repo):
        if not _postgres_scan_candidate(path):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for tag in extract_postgres_image_refs(path, text):
            yield path, tag


# ---------------------------------------------------------------------------
# Dockerfile supply-chain helpers (PR 5)
# ---------------------------------------------------------------------------

_ROOT_USER_DIRECTIVES = frozenset({"USER root", "USER 0", "USER root:root", "USER 0:0"})


def find_unpinned_dockerfile_from_lines(lines: Iterable[str]) -> list[str]:
    """Return external FROM lines that lack a digest pin (@sha256 or @${…} ARG)."""
    stage_names: set[str] = set()
    for line in lines:
        stripped = line.strip()
        if not stripped.upper().startswith("FROM "):
            continue
        parts = stripped.split()
        if len(parts) >= 4 and parts[2].upper() == "AS":
            stage_names.add(parts[3])
    violations: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped.upper().startswith("FROM "):
            continue
        ref = stripped[5:].split(" AS ")[0].split(" as ")[0].strip()
        if ref in stage_names:
            continue
        if "/" not in ref and ":" not in ref:
            continue
        if "@sha256:" in stripped:
            continue
        if re.search(r"@\$\{[^}]+\}", stripped):
            continue
        violations.append(stripped)
    return violations


def runtime_user_directives(lines: Iterable[str]) -> list[str]:
    """USER directives in the final Dockerfile stage."""
    line_list = list(lines)
    from_indices = [i for i, line in enumerate(line_list) if line.strip().upper().startswith("FROM ")]
    if not from_indices:
        return []
    runtime_stage = line_list[from_indices[-1] :]
    return [line.strip() for line in runtime_stage if line.strip().upper().startswith("USER ")]


# ---------------------------------------------------------------------------
# Pre-commit config helpers
# ---------------------------------------------------------------------------

_PRE_COMMIT_CONFIG_PATH = Path(".pre-commit-config.yaml")


def load_pre_commit_config(path: Path | None = None, repo: Path | None = None) -> dict[str, Any]:
    """Load ``.pre-commit-config.yaml`` anchored to *repo* (default: repo root)."""
    root = repo or repo_root()
    cfg_path = path or (root / _PRE_COMMIT_CONFIG_PATH)
    return yaml.safe_load(cfg_path.read_text(encoding="utf-8"))


def iter_pre_commit_hooks(
    cfg: dict[str, Any] | None = None,
    *,
    path: Path | None = None,
    repo: Path | None = None,
) -> Iterator[dict[str, Any]]:
    """Yield hook records with ``id``, ``entry``, and ``stages`` from pre-commit config."""
    config = cfg if cfg is not None else load_pre_commit_config(path=path, repo=repo)
    default_stages = config.get("default_stages", ["pre-commit", "commit"])
    for repo_entry in config["repos"]:
        for hook in repo_entry["hooks"]:
            yield {
                "id": hook["id"],
                "entry": hook.get("entry", ""),
                "stages": hook.get("stages", default_stages),
            }


# ---------------------------------------------------------------------------
# Allowlist + stale-detection helper (D23)
# ---------------------------------------------------------------------------


def assert_violations_match_allowlist(
    found: set[tuple],
    allowlist: set[tuple],
    *,
    fix_hint: str = "",
) -> None:
    """Assert that the actual-found set equals the allowlist.

    Raises with two distinct error modes:
    - "new violations" — entries in `found` not in `allowlist`
    - "stale entries" — entries in `allowlist` not in `found`

    Both modes can fire in one assertion if the allowlist is wrong AND new
    violations exist. The message lists each separately.
    """
    new = found - allowlist
    stale = allowlist - found
    if not new and not stale:
        return

    parts: list[str] = []
    if new:
        parts.append(f"new violations ({len(new)}) — fix or add to allowlist:")
        parts.extend(f"  {v}" for v in sorted(new))
    if stale:
        parts.append(f"stale entries ({len(stale)}) — violation fixed, remove from allowlist:")
        parts.extend(f"  {v}" for v in sorted(stale))
    if fix_hint:
        parts.append("")
        parts.append(fix_hint)
    raise AssertionError("\n".join(parts))


# ---------------------------------------------------------------------------
# Cross-file anchor consistency (D25)
# ---------------------------------------------------------------------------


def _pattern_for_path(path: Path, pattern_map: dict[str, str]) -> str | None:
    for path_key, pat in pattern_map.items():
        if str(path).endswith(path_key) or str(path) == path_key:
            return pat
    return None


def assert_anchor_consistency(
    sources: Iterable[tuple[Path, str]],
    pattern_map: dict[str, str],
    *,
    label: str,
) -> None:
    """Assert that every regex match in every source extracts the same anchor value.

    Uses ``finditer`` per file so multiple anchors in one file (e.g. four postgres
    services in ``ci.yml``) cannot drift undetected.
    """
    matches: list[tuple[Path, str]] = []
    for path, text in sources:
        pattern = _pattern_for_path(path, pattern_map)
        if pattern is None:
            raise AssertionError(f"{label} anchor: no pattern for {path}")
        found = list(re.finditer(pattern, text, flags=re.MULTILINE))
        if not found:
            raise AssertionError(f"{label} anchor: pattern {pattern!r} did not match in {path}")
        matches.extend((path, m.group(1)) for m in found)

    assert matches, f"non-vacuity: no {label} anchors matched"

    distinct = {value for _, value in matches}
    if len(distinct) > 1:
        by_path: dict[Path, set[str]] = {}
        for path, value in matches:
            by_path.setdefault(path, set()).add(value)
        rendered = "\n".join(
            f"  {path}: {sorted(values)}" for path, values in sorted(by_path.items(), key=lambda item: str(item[0]))
        )
        raise AssertionError(f"{label} drift across sources:\n{rendered}")


def anchor_consistency_detects_drift(
    sources: Iterable[tuple[Path, str]],
    pattern_map: dict[str, str],
    *,
    label: str,
) -> bool:
    """Return True when *sources* contain conflicting anchors (mutation self-test probe)."""
    try:
        assert_anchor_consistency(sources, pattern_map, label=label)
    except AssertionError as exc:
        return f"{label} drift" in str(exc)
    return False


# ---------------------------------------------------------------------------
# Failure-message formatter (D26)
# ---------------------------------------------------------------------------


def format_failure(
    *,
    summary: str,
    violations: list[str],
    fix_hint: str | None = None,
    docs_link: str | None = None,
) -> str:
    """Standard structure for guard failure messages.

    summary       — one-line description of what's wrong
    violations    — list of "<file>:<line>: <detail>" lines
    fix_hint      — optional one-paragraph remediation
    docs_link     — optional path/URL to the relevant pattern doc
    """
    parts: list[str] = [summary, ""]
    parts.extend(f"  {v}" for v in violations)
    if fix_hint:
        parts.extend(["", fix_hint])
    if docs_link:
        parts.extend(["", f"See: {docs_link}"])
    return "\n".join(parts)


@functools.cache
def load_hook_module(name: str) -> Any:
    """Import a ``.pre-commit-hooks/<name>.py`` script as a module.

    The hooks are standalone scripts, not an importable package, so a guard that
    wants to RUN one (rather than read its source) has to load it by path.
    Cached because several guards load the same hook and each load re-executes
    the module body.
    """
    path = repo_root() / ".pre-commit-hooks" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load hook module {name} from {path}")
    module = importlib.util.module_from_spec(spec)
    # The hooks import their shared driver as a top-level ``count_ratchet``.
    hooks_dir = str(path.parent)
    if hooks_dir not in sys.path:
        sys.path.insert(0, hooks_dir)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# e2e stack wiring detectors — the compose file, the shared TLS front, the leaf
# certificate. Shared by every guard that checks one origin's four wiring sites
# (``test_architecture_e2e_webhook_capture_wiring.py``,
# ``test_architecture_e2e_counterparty_origin_wiring.py``): each such origin is
# the SAME four questions asked about a different hostname, so the detectors
# live here and only the hostname/service/expectations belong to the guard.
# ---------------------------------------------------------------------------

#: The one TLS-terminating service every in-stack HTTPS origin is fronted by.
#: Extending the EXISTING front is the requirement; a second front would mean two
#: terminators, two certificates and two places to keep in step.
TLS_FRONT_SERVICE = "tls-proxy"

#: An nginx ``map $ssl_server_name <target> { ... }`` block.
_SNI_MAP_RE = re.compile(r"map\s+\$ssl_server_name\s+\$\w+\s*\{(?P<body>[^}]*)\}", re.DOTALL)

#: Rows of an SNI map that name a map DIRECTIVE rather than a hostname.
_SNI_MAP_DIRECTIVES = frozenset({"default", "hostnames", "volatile"})


def load_yaml(path: Path) -> dict:
    """Parse a YAML file into a dict (empty file -> ``{}``)."""
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def san_dns_names(source: str) -> tuple[str, ...]:
    """The ``SAN_DNS_NAMES`` literal from ``gen_test_tls.py``, read without importing it.

    AST rather than import: the generator pulls in ``cryptography`` and writes
    into ``.test-tls/`` at module scope in some call paths — a guard must read
    the declaration, not run the generator.
    """
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
        if "SAN_DNS_NAMES" not in targets:
            continue
        if not isinstance(node.value, ast.Tuple | ast.List):
            continue
        return tuple(e.value for e in node.value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str))
    return ()


def san_covers(san_names: tuple[str, ...], hostname: str) -> bool:
    """Whether *hostname* is covered by *san_names*, exactly or by a one-label wildcard.

    Mirrors RFC 6125 wildcard matching as TLS clients apply it: ``*.example.com``
    covers ``a.example.com`` and NOT ``a.b.example.com``.
    """
    for san in san_names:
        if san == hostname:
            return True
        if san.startswith("*.") and hostname.endswith(san[1:]) and "." not in hostname[: -len(san[1:])]:
            return True
    return False


def tls_front_aliases(compose: dict) -> list[str]:
    """Every network alias declared on the shared TLS front service."""
    service = compose.get("services", {}).get(TLS_FRONT_SERVICE) or {}
    networks = service.get("networks") or {}
    if not isinstance(networks, dict):
        return []
    aliases: list[str] = []
    for network in networks.values():
        if isinstance(network, dict):
            aliases.extend(network.get("aliases") or [])
    return aliases


def sni_map_upstreams(template: str) -> dict[str, str]:
    """``hostname -> upstream`` for every route in the template's SNI map block(s).

    The upstream half matters as much as the key: a hostname routed to the WRONG
    service is wired everywhere a guard would look and still reaches the wrong
    origin, which on a signing path reads as an unresolvable counterparty rather
    than as a compose typo.
    """
    routes: dict[str, str] = {}
    for match in _SNI_MAP_RE.finditer(template):
        for raw in match.group("body").splitlines():
            line = raw.split("#", 1)[0].strip().rstrip(";")
            if not line:
                continue
            fields = line.split()
            if fields[0] in _SNI_MAP_DIRECTIVES:
                continue
            routes[fields[0]] = fields[1] if len(fields) > 1 else ""
    return routes


def sni_map_hostnames(template: str) -> list[str]:
    """The SNI names routed by the template's ``map $ssl_server_name`` block(s)."""
    return list(sni_map_upstreams(template))


def compose_service(compose: dict, name: str) -> dict:
    """One compose service's definition, or ``{}`` when it is not declared."""
    service = compose.get("services", {}).get(name)
    return service if isinstance(service, dict) else {}


def compose_service_environment(compose: dict, name: str) -> dict[str, str]:
    """A service's ``environment:`` as a mapping, accepting both compose spellings.

    Compose allows a mapping AND a ``KEY=value`` list; a guard that reads only the
    mapping form silently passes on the other, which is the shape of a guard that
    grades nothing.
    """
    environment = compose_service(compose, name).get("environment") or {}
    if isinstance(environment, dict):
        return {str(key): "" if value is None else str(value) for key, value in environment.items()}
    if isinstance(environment, list):
        pairs = (str(entry).split("=", 1) for entry in environment)
        return {parts[0]: parts[1] if len(parts) > 1 else "" for parts in pairs}
    return {}


# ---------------------------------------------------------------------------
# BDD xfail-registration structures (tests/bdd/conftest.py)
# ---------------------------------------------------------------------------

BDD_CONFTEST_PATH = REPO_ROOT / "tests" / "bdd" / "conftest.py"


def string_constant(node: ast.expr) -> str | None:
    """The value of a ``str`` constant expression, or None for anything else."""
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def uc010_wired_tags() -> set[str]:
    """Every ``T-UC-010-*`` tag string literal inside the ``_UC010_WIRED_TAGS``
    set literal in conftest.py.

    ``_UC010_WIRED_TAGS`` is a nested (function-local) set literal, not a
    module-level assignment, so it is located by walking the whole AST for a
    ``Name`` target called ``_UC010_WIRED_TAGS`` rather than via a module-level
    lookup. Any T-UC-010 tag absent from it fast-xfails via the generic dormant
    fallback independent of ``_XFAIL_TAGS``/``_SELECTIVE_XFAIL`` — so it can
    never be "stale by graduation" and must count as active for the stale-
    citation guard's purposes, and it must not claim a graded production gap
    for the reason-text guard's purposes.
    """
    tree = ast.parse(BDD_CONFTEST_PATH.read_text(encoding="utf-8"))
    wired: set[str] | None = None
    for node in ast.walk(tree):
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign) and node.target is not None:
            targets = [node.target]
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and target.id == "_UC010_WIRED_TAGS":
                assert isinstance(node.value, ast.Set), "_UC010_WIRED_TAGS is not a set literal"
                wired = {tag for elt in node.value.elts if (tag := string_constant(elt)) is not None}
    assert wired is not None, "_UC010_WIRED_TAGS not found in conftest.py"
    return wired


#: The transport-wrapper inventory, shared by every guard that walks the wrappers.
#: Lifted out of tests/unit/test_architecture_wrapper_typed_params.py, which owned it
#: and was therefore IMPORTED BY a sibling guard -- a cross-test-module import that
#: test_architecture_no_cross_test_module_imports.py had to allowlist. The constant is
#: not that guard's subject, it is shared vocabulary, so it belongs here. Same move as
#: string_constant/uc010_wired_tags above.
# MCP wrapper functions to check (module_path, function_name)
MCP_WRAPPERS = [
    ("src.core.tools.products", "get_products"),
    ("src.core.tools.media_buy_create", "create_media_buy"),
    ("src.core.tools.media_buy_update", "update_media_buy"),
    ("src.core.tools.media_buy_delivery", "get_media_buy_delivery"),
    ("src.core.tools.media_buy_list", "get_media_buys"),
    ("src.core.tools.creatives.sync_wrappers", "sync_creatives"),
    ("src.core.tools.creatives.listing", "list_creatives"),
    ("src.core.tools.properties", "list_authorized_properties"),
    ("src.core.tools.accounts", "list_accounts"),
    ("src.core.tools.accounts", "sync_accounts"),
    ("src.core.tools.capabilities", "get_adcp_capabilities"),
    ("src.core.tools.creative_formats", "list_creative_formats"),
]

# A2A raw wrapper functions to check (module_path, function_name)
A2A_RAW_WRAPPERS = [
    ("src.core.tools.products", "get_products_raw"),
    ("src.core.tools.media_buy_create", "create_media_buy_raw"),
    ("src.core.tools.media_buy_update", "update_media_buy_raw"),
    ("src.core.tools.media_buy_delivery", "get_media_buy_delivery_raw"),
    ("src.core.tools.media_buy_list", "get_media_buys_raw"),
    ("src.core.tools.creatives.sync_wrappers", "sync_creatives_raw"),
    ("src.core.tools.creatives.listing", "list_creatives_raw"),
    ("src.core.tools.properties", "list_authorized_properties_raw"),
    ("src.core.tools.accounts", "list_accounts_raw"),
    ("src.core.tools.accounts", "sync_accounts_raw"),
    ("src.core.tools.capabilities", "get_adcp_capabilities_raw"),
    ("src.core.tools.creative_formats", "list_creative_formats_raw"),
    ("src.core.tools.signals", "get_signals_raw"),
    ("src.core.tools.signals", "activate_signal_raw"),
    ("src.core.tools.performance", "update_performance_index_raw"),
]


# ---------------------------------------------------------------------------
# BDD collection helper (e2e_rest transport fitness)
# ---------------------------------------------------------------------------


def collect_bdd_node_ids_with_e2e_enabled(
    target: str, *, randomly_seed: int | None = None, timeout: int = 300
) -> list[str]:
    """Collect pytest node ids under *target* with BDD_E2E_ENABLED=true.

    For a test that compares two seeded collections of one module, which one real
    run cannot answer: it has one seed. -n0 satisfies the BDD_E2E_ENABLED xdist
    guard; addopts is cleared so -q prints bare nodeids.

    *randomly_seed* selects the collection ORDER. The default (``None``)
    disables pytest-randomly, which is what a caller asserting "this scenario
    is collected" wants: one stable order. A caller asserting that collection
    does not DEPEND on order passes two different seeds and compares — the
    suite runs with pytest-randomly live and a fresh seed per run
    (``tox.ini`` [testenv:bdd-inprocess-s{1,2}] does not pass ``-p no:randomly``), so
    order-sensitive collection shows up there as a per-run flap.
    """
    order = ["-p", "no:randomly"] if randomly_seed is None else ["-p", "randomly", f"--randomly-seed={randomly_seed}"]
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            target,
            "--collect-only",
            "-q",
            "-o",
            "addopts=",
            *order,
            "-n0",
        ],
        cwd=repo_root(),
        env={**unpublished_env(), "BDD_E2E_ENABLED": "true", "BDD_XDIST_N": "0"},
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    assert proc.returncode == 0, f"{target} collection failed (rc={proc.returncode}):\n{proc.stderr[-2000:]}"
    return [line.strip() for line in proc.stdout.splitlines() if "::" in line]


def scan_src(
    detector: Callable[[ast.Module], list[int]],
    *,
    exempt: frozenset[str] = frozenset(),
    skip_prefixes: tuple[str, ...] = (),
    scan_dirs: list[Path] | None = None,
) -> dict[str, list[int]]:
    """Run *detector* over ``src/``, returning ``{repo_relative_path: [line, ...]}``.

    The one walk every src-scanning guard needs, so a guard supplies only what
    it detects. Files with no findings are omitted; keys are :func:`rel` spelling
    (``path.relative_to(REPO_ROOT).as_posix()``), and every suppression constant must
    be written in that same spelling.

    Suppression has two axes, and they are NOT the same rule:

    ``exempt`` is a per-file SANCTIONED VIOLATION — "this file does the thing,
    and that is allowed". Every entry must actually be flagged by the detector,
    or it is a dead exemption and this function RAISES. A dead entry is worse
    than no entry: it reads as a considered decision while suppressing nothing,
    and it silently pre-authorizes the violation if the file ever acquires one.

    ``skip_prefixes`` is a SCOPE BOUNDARY — "this subtree is out of scope". Most
    files under a boundary are legitimately clean, so requiring each to be
    flagged would red the build on innocent files. The rule is weaker and
    matches the intent: at least ONE file under the prefix must be flagged, or
    the prefix is dead scope, and this function RAISES.

    Both are raises rather than a sibling meta-test on purpose. A separate test
    would DETECT a dead suppression; raising here makes one unwritable, which is
    the difference between adding another check and removing the ability to make
    the mistake.
    """
    root = REPO_ROOT / "src"
    findings: dict[str, list[int]] = {}
    suppressed_exempt: dict[str, list[int]] = {}
    suppressed_prefix: dict[str, list[int]] = {}

    for tree, rel_path in iter_module_trees(scan_dirs if scan_dirs is not None else [root]):
        lines = detector(tree)
        if not lines:
            continue
        if rel_path in exempt:
            suppressed_exempt[rel_path] = lines
        elif any(rel_path.startswith(prefix) for prefix in skip_prefixes):
            suppressed_prefix[rel_path] = lines
        else:
            findings[rel_path] = lines

    dead_exempt = sorted(exempt - set(suppressed_exempt))
    if dead_exempt:
        raise AssertionError(
            f"dead exemption(s) {dead_exempt}: the detector finds nothing in these files, so the "
            "entry suppresses nothing while reading as a sanctioned violation — and it would "
            "silently pre-authorize one if the file ever acquired it. Delete the entry."
        )

    dead_prefixes = sorted(
        prefix for prefix in skip_prefixes if not any(p.startswith(prefix) for p in suppressed_prefix)
    )
    if dead_prefixes:
        raise AssertionError(
            f"dead scope boundary/boundaries {dead_prefixes}: no file under this prefix is flagged "
            "by the detector, so the skip excludes nothing today and would silently permit a "
            "violation the moment one appears there. Delete the prefix."
        )

    return findings


def scan_rows[Row](
    roots: Iterable[Path],
    detector: Callable[[ast.Module, str], Iterable[Row]],
    *,
    skip: Callable[[str], bool] | None = None,
) -> list[Row]:
    """Every row *detector* gives over the modules *roots* name, in scan order.

    The sibling of :func:`scan_src` for a guard whose rows are keys, ``(path, function, ...)``,
    rather than line numbers. A root is a directory, scanned for every ``.py`` under it
    (:func:`iter_module_trees`), or one module's file, so a guard that grades named modules
    reads them here too. ``detector(tree, relpath)`` yields one module's rows, with the
    :func:`rel` path, and this owns the parse, the walk and the accumulation, so a guard
    supplies only what it detects. A file ``skip(relpath)`` names is not scanned.

    It RAISES on a root that is neither a directory nor a file, and on a scan that grades no
    module. A guard pointed at a path that does not exist, or one whose skip names every
    file, finds nothing and passes, which is indistinguishable from a clean tree.
    """
    roots = list(roots)
    missing = sorted(rel(root) for root in roots if not (root.is_dir() or root.is_file()))
    if missing:
        raise AssertionError(f"scan root(s) {missing} do not exist: the scan would grade nothing and pass")
    rows: list[Row] = []
    scanned = 0
    for root in roots:
        modules = iter_module_trees([root]) if root.is_dir() else [(parse_module(root), rel(root))]
        for tree, relpath in modules:
            if skip is not None and skip(relpath):
                continue
            scanned += 1
            rows.extend(detector(tree, relpath))
    if not scanned:
        raise AssertionError(f"no module under {[rel(root) for root in roots]} was scanned: the guard grades nothing")
    return rows


def assert_guard_subject_resolves(module_path: str, *names: str, why: str) -> None:
    """Assert every one of *names* still exists in *module_path*.

    A guard that scans for a symbol BY STRING keeps passing after that symbol is
    renamed: it finds nothing, which is indistinguishable from finding nothing
    wrong. Resolving the name here makes the rename fail loudly instead. Use
    ``importlib`` rather than a module-level import so a heavy subject does not
    abort collection for the whole unit run.

    *why* states what goes unguarded if the name is gone, so the failure explains
    the consequence rather than only the fact.
    """
    import importlib

    module = importlib.import_module(module_path)
    missing = sorted(n for n in names if not hasattr(module, n))
    assert not missing, f"{missing} no longer exist(s) in {module_path}. {why}"


def assert_guard_vocabulary_contains(mine: set[str], theirs: set[str], *, why: str) -> None:
    """Assert the guard's own vocabulary (*mine*) is still covered by *theirs*.

    Containment, deliberately not derivation: deriving the guard's vocabulary
    FROM production would make it track whatever production says, which grades
    nothing. Asserting containment catches production dropping a member the
    guard was written to watch.
    """
    missing = sorted(mine - theirs)
    assert not missing, f"{missing} no longer covered. {why}"


# Every casing of a pinned auth scheme that a hand-written comparison might use.
#
# ONE copy, because two diverged. Each guard that cares about scheme literals had
# its own set, and measured at the point of extraction the inline-resolution copy
# was missing "BEARER" and "HMAC_SHA256" -- so an inline comparison against those
# two spellings was invisible to it while the sibling guard recognised them. That
# is CLAUDE.md's stated reason for the DRY invariant having already happened: the
# next person fixing one copy missed the other.
#
# Deliberately NOT derived from the enum. The whole point is catching a WRONG
# casing, so the variants are hand-held; a containment test asserts the pin's own
# values are present, which is what catches a pin bump adding a scheme.
SCHEME_LITERAL_CASINGS: frozenset[str] = frozenset(
    {
        "Bearer",
        "bearer",
        "BEARER",
        "HMAC-SHA256",
        "hmac-sha256",
        "hmac_sha256",
        "HMAC_SHA256",
        "Basic",
        "basic",
    }
)


def assert_scanned_paths_exist(paths: Iterable[str], *, why: str) -> None:
    """Assert every path a guard scans still exists.

    A guard whose scan set names a file by path drains silently when that file is
    renamed or deleted: it reads nothing, finds nothing, and reports clean. The
    scan set is the guard's subject as much as any symbol is, and it has the same
    failure mode -- absence is indistinguishable from compliance.
    """
    missing = sorted(p for p in paths if not (REPO_ROOT / p).exists())
    assert not missing, f"scanned path(s) {missing} no longer exist. {why}"


# ---------------------------------------------------------------------------
# ast-grep probes
# ---------------------------------------------------------------------------

AST_GREP_CONFIG = "sgconfig.yml"
AST_GREP_RULE_DIR = ".ast-grep"


def venv_ast_grep() -> Path:
    """The venv-local ast-grep -- what ``uv run ast-grep`` resolves to, and nothing else.

    Resolved next to ``sys.executable`` (``.exe`` on Windows) and NOWHERE ELSE, on purpose.
    A PATH lookup would find a homebrew binary that exists on a developer machine and not
    in CI, so a guard would pass locally while the ``quality-ci`` line it grades failed in
    CI with command-not-found.

    Absence FAILS, it does not skip: a skip is the same silent nothing-graded outcome as a
    ``quality-ci`` line arranged to tolerate the binary's absence. The fix is to declare
    ``ast-grep-cli`` in the pyproject dev group.
    """
    candidate = Path(sys.executable).parent / ("ast-grep.exe" if os.name == "nt" else "ast-grep")
    assert candidate.exists(), (
        f"{candidate} does not exist: ast-grep is not installed in this environment's venv. "
        "Declare `ast-grep-cli` in the pyproject dev group so `uv run ast-grep` resolves -- "
        "a binary on PATH is deliberately NOT used, because relying on it would let a guard "
        "pass while the make quality-ci line fails in CI."
    )
    return candidate


def stage_ast_grep_root(tmp_dir: Path) -> Path:
    """A disposable project root holding the REAL ``sgconfig.yml`` and ``.ast-grep/`` rules.

    A probe module written under it at the repo-relative path a rule's ``files:`` glob
    covers is matched exactly as it would be in the live tree: ast-grep resolves the glob
    against the directory holding the config, and the config and rule files are the
    committed ones, copied. The probe is never written into ``src/`` or ``tests/``
    themselves. There it is a file every other guard's scan can list and then fail to
    read once the probe's own case deletes it — under xdist a race between workers, seen
    as ``FileNotFoundError`` on ``_synthetic_identity_probe_*.py`` in
    ``test_transport_agnostic_impl`` (CI run 36858146603).
    """
    root = tmp_dir / "ast-grep-root"
    root.mkdir()
    shutil.copy2(repo_root() / AST_GREP_CONFIG, root / AST_GREP_CONFIG)
    shutil.copytree(repo_root() / AST_GREP_RULE_DIR, root / AST_GREP_RULE_DIR)
    return root


def write_ast_grep_probe(root: Path, rel_dir: str, source: str, *, stem: str = "_synthetic_probe") -> str:
    """Write *source* at a unique path under *rel_dir* inside *root*; return it relative to *root*."""
    rel_path = f"{rel_dir}/{stem}_{uuid.uuid4().hex}.py"
    path = root / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return rel_path


# ── run_all_tests.sh: which services the in-network runner starts ───────────

#: The line that brings the in-network stack up. Matched rather than parsed: the
#: runner is a shell script, and the service list is the one thing here that has
#: to stay in step with compose.
_RUNNER_UP_LINE_RE = re.compile(r"^dc up -d (?P<services>.+)$", re.MULTILINE)

#: A ``dc run --use-aliases ... <service> <cmd>`` invocation. A run container started
#: WITH ``--use-aliases`` joins the network under its compose service's aliases, so nginx
#: resolves an SNI route to it exactly as it does to an ``up -d`` service. Without the flag
#: it would not, which is why the flag is what this matches on rather than ``dc run`` alone.
_RUNNER_RUN_ALIASED_RE = re.compile(r"^dc run\b(?P<args>[^\n]*--use-aliases[^\n]*)$", re.MULTILINE)


def runner_started_services(source: str) -> list[str]:
    """Every service ``run_all_tests.sh`` makes reachable on the network.

    TWO START FORMS, because the runner uses two. ``dc up -d`` names long-lived
    services. ``dc run --use-aliases`` starts the suite container, and the flag is
    what puts it on the network under its compose aliases — so nginx resolves an SNI
    route to it identically. Reading only the ``up`` line reported the suite container
    as never started, which is a false 502 warning for a service the server really can
    dial (the storyboard runner's own webhook receiver is routed to it).
    """
    match = _RUNNER_UP_LINE_RE.search(source)
    started = match.group("services").split() if match else []
    for run in _RUNNER_RUN_ALIASED_RE.finditer(source):
        # The service name is the first bare word after the flags and any `-e K=V`
        # pairs; everything after it is the command to run inside the container.
        tokens = run.group("args").split()
        skip_next = False
        for token in tokens:
            if skip_next:
                skip_next = False
                continue
            if token in {"-e", "--env", "-v", "--volume", "-w", "--workdir"}:
                skip_next = True
                continue
            if token.startswith("-") or token.startswith("$"):
                continue
            started.append(token)
            break
    return started
