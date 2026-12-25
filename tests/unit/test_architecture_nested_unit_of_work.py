"""Guard: a write never escapes the transaction that owns it by opening a second unit.

The sibling guard ``test_architecture_uow_effect_boundary.py`` covers the EFFECT
half of GH #1970 — an outbound call or notification that a rollback cannot undo.
This guard covers the WRITE half, the shape GH #2002 removed: a request
owns a unit of work, and a helper it calls opens its OWN. The rows that helper
writes then commit on their own transaction, so the owning request's rollback
does not reach them (a preview leaves them behind) and — worse — the helper's exit
tears the session out from under its caller.

WHY THE SESSION TEARS. ``get_db_session()`` yields the THREAD-SCOPED session
(``database_session.py``): the same ``Session`` object the outer unit already
holds, with no nesting refcount. The inner unit's ``__exit__`` runs
``session.close(); scoped.remove()``, so the outer unit is left holding a closed
session; on a preview branch the inner rollback discards the OUTER unit's writes too.
That is GH #1644 (site 1 in its comment thread), a live P1 defect, and it is what
this guard measures.

WHAT COUNTS AS TRANSACTIONAL CONTEXT — measured, not assumed. This is the trap
the sibling guard's docstring names, and it is sharper here. The prkv.16 disease
scan (recorded on the bead, "Scan B") found ZERO lexically nested
``with XUoW(...)`` blocks across all 67 unit-opening sites in ``src/``. A detector
phrased as "no ``with UoW`` inside a ``with UoW``" therefore grades NOTHING while
looking thorough. So does the inverse phrasing "a function that RECEIVES a uow
must not open its own unit" — measured over all of ``src/``, it flags zero sites
(clause C below), because the offenders do not receive one; they are simply
CALLED from inside someone else's open unit. Only a call-graph-aware rule catches
them:

  * clause A — a call made while a unit is lexically open, to a function that
    (transitively, import-resolved) opens its own unit
  * clause B — the same, where the transactional context is that the ENCLOSING
    function was handed someone else's session/uow/repository
  * clause C — a function handed a transaction handle that opens its own unit
    inline anyway, without conditioning on that handle being absent

Measured on the tree this guard was written against: clause A finds 1 site, clause
B finds 1 more, clause C finds 0. Clause C is kept as the DEFINITION-SITE pin for
prkv.16's fix (``_create_sync_workflow_steps`` now takes ``uow: CreativeUoW``;
re-adding a ``with WorkflowUoW(...)`` to its body must redden something) and is
declared here as currently grading zero rather than being presented as coverage.

THE SANCTIONED FORM is "join the caller's transaction when given one, own one
otherwise" — ``_assignments.py`` (``if uow is None: uow = stack.enter_context(...)``)
and ``blueprints/creatives.py`` (``AdminCreativeUoW(t) if db_session is None else
nullcontext()``). Two exemptions follow from it, and both are earned, not assumed:
a CALL is clean when the call site hands the callee a transaction handle, and a
conditional open is clean when it is guarded on that handle being ``None``.

RESOLUTION IS DELIBERATELY NARROW, and the gap is pinned in ``KNOWN_UNCOVERED``
rather than left silent: only ``ast.Name`` calls resolved through the module's own
imports or its module-level defs are followed. A method call (``self._helper()``)
or a callable pulled from a registry is NOT resolved, so it is not caught.
Widening resolution by simple name alone was measured first: it returned ten hits
where import-resolved lookup returns two, the eight extras being chains through
unrelated functions that merely share a name — noise that gets a guard weakened
rather than obeyed.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass

import pytest

from tests.unit._architecture_helpers import (
    REPO_ROOT,
    assert_violations_match_allowlist,
    collect_visitor_violations,
    import_map,
    module_name_for,
    parse_sources,
    read_source_roots,
    structural_guard_marker_re,
)

#: Directories this guard governs. Pinned by a meta-test so it cannot silently narrow.
SCAN_ROOTS = ("src",)

#: How many call-graph hops to follow from a call site before giving up.
#: Measured: the violation set is identical at 1, 2, 3 and 5 hops, so this buys
#: indirection coverage at zero false-positive cost. Pinned by a meta-test.
MAX_CALL_DEPTH = 3

#: Parameter names that mean "you were handed someone else's open transaction".
_HANDLE_NAMES = frozenset({"uow", "session", "db_session"})
_HANDLE_SUFFIXES = ("_uow", "_session", "_repo")

#: Shapes that DO nest a unit of work and that this guard does NOT catch.
#: Declared so the limit is a stated one. Extend resolution when one shows up.
KNOWN_UNCOVERED = (
    "self._helper()",  # method call — receiver type is not resolved
    "handler()",  # a callable pulled out of a registry/dict
    "getattr(mod, name)()",  # dynamic dispatch
)

#: Sites allowed to keep a nested unit, as (path, enclosing function, callee).
#: Line numbers are deliberately absent so a refactor does not churn the list.
#: SHRINK-ONLY. Each entry is an OPEN defect, not a blessing — when its ticket
#: lands, ``assert_violations_match_allowlist`` reports the entry as stale and
#: fails until it is deleted.
ALLOWLIST: frozenset[tuple[str, str, str]] = frozenset(
    {
        # FIXME(#1644): each holds a get_db_session() session open across a call that opens
        # its own session on the same thread-scoped registry, and that exit closes the outer one.
        ("src/admin/blueprints/auth.py", "tenant_login", "get_oidc_config_for_auth"),
        ("src/admin/blueprints/operations.py", "approve_media_buy", "approve_media_buy_through_writer"),
        ("src/admin/blueprints/principals.py", "list_principals", "get_tenant_config_from_db"),
        ("src/admin/blueprints/products.py", "add_product", "_render_add_product_form"),
        ("src/admin/services/dashboard_service.py", "get_dashboard_metrics", "get_business_activities"),
        ("src/admin/tests/unit/test_auth.py", "test_is_super_admin_with_domain", "is_super_admin"),
        ("src/admin/tests/unit/test_auth.py", "test_is_super_admin_with_email", "is_super_admin"),
        ("src/admin/tests/unit/test_utils.py", "test_get_tenant_config_not_found", "get_tenant_config_from_db"),
        ("src/core/format_resolver.py", "_get_product_format_override", "get_format"),
        ("src/services/auth_config_service.py", "get_auth_config_summary", "is_oidc_config_valid"),
        ("src/services/auth_config_service.py", "get_oidc_config_for_auth", "is_oidc_config_valid"),
        ("src/services/background_sync_service.py", "_run_sync_thread", "update_progress"),
    }
)

_MARKER = structural_guard_marker_re("nested-unit-of-work")


# ---------------------------------------------------------------------------
# Shape predicates
# ---------------------------------------------------------------------------


def _opens_unit_of_work(expr: ast.expr) -> bool:
    """``CreativeUoW(...)``, ``get_db_session()``, or ``stack.enter_context(CreativeUoW(...))``.

    ``get_db_session()`` counts: it hands out the same thread-scoped session a unit does and
    closes it on exit the same way, so holding one across a unit-opener tears it (#1644).
    """
    if isinstance(expr, ast.Call):
        name = ast.unparse(expr.func)
        if name.endswith("UoW") or name.split(".")[-1] == "get_db_session":
            return True
        if name.endswith("enter_context"):
            return any(_opens_unit_of_work(arg) for arg in expr.args)
    return False


def _own_body(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.stmt]:
    """*fn*'s statements, excluding functions nested inside it.

    A nested ``def`` has its own qualname in the index, so counting its body
    here would let one unrelated inner helper mark the outer function as a
    unit-opener — the same blinding the sibling guard hit with ``ast.walk``.
    """
    return [s for s in fn.body if not isinstance(s, ast.FunctionDef | ast.AsyncFunctionDef)]


def _walk_own_body(fn: ast.FunctionDef | ast.AsyncFunctionDef):
    for stmt in _own_body(fn):
        yield from ast.walk(stmt)


def _function_opens_unit(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for node in _walk_own_body(fn):
        if isinstance(node, ast.With | ast.AsyncWith) and any(_opens_unit_of_work(i.context_expr) for i in node.items):
            return True
        if isinstance(node, ast.Call) and _opens_unit_of_work(node):
            return True
    return False


def _transaction_handle_params(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[str, ...]:
    """Parameters through which the caller's open transaction arrives."""
    names: list[str] = []
    for arg in list(fn.args.args) + list(fn.args.kwonlyargs) + list(fn.args.posonlyargs):
        annotation = ast.unparse(arg.annotation) if arg.annotation else ""
        if (
            arg.arg in _HANDLE_NAMES
            or arg.arg.endswith(_HANDLE_SUFFIXES)
            or "UoW" in annotation
            or "Repository" in annotation
        ):
            names.append(arg.arg)
    return tuple(names)


def _hands_over_transaction(call: ast.Call) -> bool:
    """The call site gives the callee its open transaction, so the callee joins it."""
    for kw in call.keywords:
        if kw.arg and (kw.arg in _HANDLE_NAMES or kw.arg.endswith(_HANDLE_SUFFIXES)):
            return True
    for arg in call.args:
        rendered = ast.unparse(arg).lower()
        if rendered.split(".")[0] in _HANDLE_NAMES or rendered.endswith((".session", *_HANDLE_SUFFIXES)):
            return True
    return False


def _guards_on_absent_handle(test: ast.expr, handles: tuple[str, ...]) -> bool:
    """``if uow is None:`` / ``if not db_session:`` — the sanctioned conditional open."""
    rendered = ast.unparse(test)
    return any(f"{h} is None" in rendered or f"not {h}" in rendered for h in handles)


# ---------------------------------------------------------------------------
# Cross-module index
# ---------------------------------------------------------------------------

Violation = tuple[str, str, str]


def _terminal_rollback_path(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    node: ast.ExceptHandler,
    handles: tuple[str, ...],
    imports: dict[str, tuple[str, str]],
) -> bool:
    """Prove the narrow failure path ended every borrowed Session transaction.

    Only direct rollbacks, an opener with inert captured arguments, and bare
    reraises are accepted. No other reference may alias or reopen the handles.
    The final raise also makes the path terminal if the context suppresses one.
    This does not change lexical-unit depth or the call graph's opener edges.
    """
    if not handles or len(node.body) != len(handles) + 2:
        return False
    args = {arg.arg: arg for arg in [*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs]}
    for handle in handles:
        annotation = args.get(handle).annotation if handle in args else None
        if not isinstance(annotation, ast.Name) or imports.get(annotation.id) != ("sqlalchemy.orm", "Session"):
            return False

    rolled_back: set[str] = set()
    allowed_receivers: set[int] = set()
    for stmt in node.body[:-2]:
        call = stmt.value if isinstance(stmt, ast.Expr) else None
        if not isinstance(call, ast.Call) or call.args or call.keywords or not isinstance(call.func, ast.Attribute):
            return False
        receiver = call.func.value
        if call.func.attr != "rollback" or not isinstance(receiver, ast.Name) or receiver.id not in handles:
            return False
        rolled_back.add(receiver.id)
        allowed_receivers.add(id(receiver))
    if rolled_back != set(handles):
        return False
    for n in ast.walk(fn):
        if isinstance(n, ast.Name) and n.id in handles and id(n) not in allowed_receivers:
            return False
        # Except bindings, import aliases, def/class names and match captures
        # bind strings rather than ast.Name(Store); they must not replace a handle.
        if n is not fn and any(getattr(n, key, None) in handles for key in ("name", "asname", "rest")):
            return False
        if isinstance(n, ast.alias) and (n.asname or n.name.split(".")[0]) in handles:
            return False

    block, terminal = node.body[-2:]
    if not isinstance(block, ast.With) or len(block.items) != 1 or len(block.body) != 1:
        return False
    if any(not isinstance(n, ast.Raise) or n.exc is not None or n.cause is not None for n in [block.body[0], terminal]):
        return False
    item = block.items[0]
    call = item.context_expr
    if item.optional_vars is not None or not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name):
        return False
    return all(
        isinstance(arg, ast.Name | ast.Constant) for arg in [*call.args, *(kw.value for kw in call.keywords)]
    ) and all(kw.arg is not None for kw in call.keywords)


@dataclass(frozen=True)
class _Index:
    trees: dict[str, ast.Module]
    lines: dict[str, list[str]]
    opens_own: dict[str, bool]
    handles: dict[str, tuple[str, ...]]
    imports: dict[str, dict[str, tuple[str, str]]]
    modules: dict[str, str]
    edges: dict[str, frozenset[str]]
    terminal_rollback: frozenset[str]


def build_index(sources: dict[str, str]) -> _Index:
    """Index every module ONCE: what each function opens, receives, and calls."""
    trees, lines = parse_sources(sources)

    opens_own: dict[str, bool] = {}
    handles: dict[str, tuple[str, ...]] = {}
    imports: dict[str, dict[str, tuple[str, str]]] = {}
    modules = {module_name_for(relpath): relpath for relpath in trees}
    functions: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for relpath, tree in trees.items():
        imports[relpath] = import_map(relpath, tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                qualname = f"{relpath}::{node.name}"
                opens_own[qualname] = _function_opens_unit(node)
                handles[qualname] = _transaction_handle_params(node)
                functions[qualname] = node

    terminal_rollback = frozenset(
        name
        for name, fn in functions.items()
        if any(
            _terminal_rollback_path(fn, node, handles[name], imports[name.split("::")[0]])
            for node in ast.walk(fn)
            if isinstance(node, ast.ExceptHandler)
        )
    )
    index = _Index(trees, lines, opens_own, handles, imports, modules, {}, terminal_rollback)
    edges: dict[str, set[str]] = {}
    for relpath, tree in trees.items():
        for caller, call in _iter_calls_with_enclosing_qualname(relpath, tree):
            if not isinstance(call.func, ast.Name):
                continue
            callee = resolve(index, relpath, call.func.id)
            if callee and (not _hands_over_transaction(call) or callee in terminal_rollback):
                edges.setdefault(caller, set()).add(callee)
    return _Index(
        trees,
        lines,
        opens_own,
        handles,
        imports,
        modules,
        {k: frozenset(v) for k, v in edges.items()},
        terminal_rollback,
    )


def _iter_calls_with_enclosing_qualname(relpath: str, tree: ast.Module):
    stack: list[str] = []

    def walk(node: ast.AST):
        entered = False
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            stack.append(f"{relpath}::{node.name}")
            entered = True
        if isinstance(node, ast.Call) and stack:
            yield stack[-1], node
        for child in ast.iter_child_nodes(node):
            yield from walk(child)
        if entered:
            stack.pop()

    yield from walk(tree)


def resolve(index: _Index, relpath: str, name: str) -> str | None:
    """A bare call name -> the qualname of the function it refers to, or None.

    Imports first (``from ._sync import _sync_creatives_impl``), then the calling
    module's own defs. One hop through a package ``__init__`` re-export is
    followed, because ``src/core/tools/creatives/__init__.py`` is exactly that.
    """
    imported = index.imports.get(relpath, {}).get(name)
    if imported:
        target, original = imported
        candidate = index.modules.get(target)
        if not candidate:
            return None
        if f"{candidate}::{original}" in index.opens_own:
            return f"{candidate}::{original}"
        if candidate.endswith("__init__.py"):
            reexport = index.imports.get(candidate, {}).get(original)
            if reexport:
                inner = index.modules.get(reexport[0])
                if inner and f"{inner}::{reexport[1]}" in index.opens_own:
                    return f"{inner}::{reexport[1]}"
        return None
    qualname = f"{relpath}::{name}"
    return qualname if qualname in index.opens_own else None


def opening_chain(
    index: _Index,
    qualname: str,
    budget: int,
    seen: frozenset[tuple[str, bool]] = frozenset(),
    *,
    through: frozenset[str] | None = None,
) -> list[str] | None:
    """Find an opener chain, optionally required to pass a node in *through*.

    Search every branch within the same depth budget: the first ordinary opener
    must not hide another branch that terminates the caller's transaction.
    """
    if through is not None and qualname in through:
        through = None
    # Revisiting a node after satisfying the requirement is a different state:
    # an optional opener can delegate to a terminal guard, then open its unit.
    state = (qualname, through is None)
    if state in seen:
        return None
    seen = seen | {state}
    if index.opens_own.get(qualname) and through is None:
        return [qualname]
    if budget <= 0:
        return None
    for callee in sorted(index.edges.get(qualname, ())):
        rest = opening_chain(index, callee, budget - 1, seen, through=through)
        if rest:
            return [qualname] + rest
    return None


# ---------------------------------------------------------------------------
# Detector
# ---------------------------------------------------------------------------


class _NestedUnitTracker(ast.NodeVisitor):
    """Calls that open a second unit while one is already open, plus clause C."""

    def __init__(self, index: _Index, relpath: str) -> None:
        self._index = index
        self._relpath = relpath
        self._lines = index.lines.get(relpath, [])
        self.violations: list[Violation] = []
        self._uow_depth = 0
        self._handles: tuple[str, ...] = ()
        self._whole_body_is_transactional = False
        self._enclosing_def = "<module>"
        self._function: ast.FunctionDef | ast.AsyncFunctionDef | None = None

    # -- clause B + clause C are decided on entering a function ------------

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:  # noqa: N802
        previous = (
            self._enclosing_def,
            self._whole_body_is_transactional,
            self._handles,
            self._uow_depth,
            self._function,
        )
        self._enclosing_def = node.name
        self._function = node
        handles = self._index.handles.get(f"{self._relpath}::{node.name}", ())
        if handles:
            # Clause B: it was handed someone else's transaction, so its whole
            # body runs with that transaction open.
            self._handles = handles
            self._whole_body_is_transactional = True
        else:
            # Otherwise INHERIT: a nested def declares no parameters of its own
            # but closes over the enclosing ones, so resetting to False here
            # would let "move the call into a nested def" evade the guard.
            self._handles = previous[2]
            self._whole_body_is_transactional = previous[1]
        # Depth is per-function: a `with` block in the caller does not extend
        # lexically into a callee's body.
        self._uow_depth = 0
        self._check_inline_open(node, handles)
        self.generic_visit(node)
        self._enclosing_def, self._whole_body_is_transactional, self._handles, self._uow_depth, self._function = (
            previous
        )

    visit_AsyncFunctionDef = visit_FunctionDef  # noqa: N815

    def _check_inline_open(self, fn: ast.FunctionDef | ast.AsyncFunctionDef, handles: tuple[str, ...]) -> None:
        """Clause C: handed a transaction, opens its own anyway."""
        if not handles:
            return

        def scan(node: ast.AST, guarded: bool) -> None:
            if isinstance(node, ast.If):
                inner = guarded or _guards_on_absent_handle(node.test, handles)
                for child in node.body:
                    scan(child, inner)
                for child in node.orelse:
                    scan(child, guarded)
                return
            if isinstance(node, ast.IfExp) and _guards_on_absent_handle(node.test, handles):
                return
            if isinstance(node, ast.With | ast.AsyncWith):
                for item in node.items:
                    if _opens_unit_of_work(item.context_expr) and not guarded and not self._is_marked(node.lineno):
                        self.violations.append((self._relpath, fn.name, f"opens {ast.unparse(item.context_expr)}"))
                # Only the BODY is descended into: the item expression has just
                # been judged, and re-walking it would report the same open
                # twice (once as a with-item, once as the bare call inside it).
                for child in node.body:
                    scan(child, guarded)
                return
            if isinstance(node, ast.Call) and _opens_unit_of_work(node):
                if not guarded and not self._is_marked(node.lineno):
                    self.violations.append((self._relpath, fn.name, f"opens {ast.unparse(node)}"))
                return
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                    continue
                scan(child, guarded)

        for stmt in _own_body(fn):
            scan(stmt, False)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:  # noqa: N802
        previous = self._whole_body_is_transactional
        if self._function is not None and _terminal_rollback_path(
            self._function, node, self._handles, self._index.imports.get(self._relpath, {})
        ):
            self._whole_body_is_transactional = False
        self.generic_visit(node)
        self._whole_body_is_transactional = previous

    # -- clause A ---------------------------------------------------------

    def visit_With(self, node: ast.With) -> None:  # noqa: N802
        # Either the with-item opens a unit (`with CreativeUoW(...)`), or the
        # block's BODY enters one on a stack (`uow = stack.enter_context(...)`)
        # — the latter is a plain statement, not a with-item, so checking only
        # context_expr misses sync_creatives, the module under change. Only an
        # ``enter_context`` call counts from the body: a unit opened there by its own
        # ``with`` is open only inside that inner block, which this visitor reaches as a
        # With of its own. Counting it here made the OUTER block's every call "inside a
        # unit", including the outer with-item itself, which runs before any unit opens.
        opens = any(_opens_unit_of_work(item.context_expr) for item in node.items) or any(
            ast.unparse(sub.func).endswith("enter_context") and _opens_unit_of_work(sub)
            for stmt in node.body
            for sub in ast.walk(stmt)
            if isinstance(sub, ast.Call)
        )
        self._uow_depth += 1 if opens else 0
        self.generic_visit(node)
        self._uow_depth -= 1 if opens else 0

    visit_AsyncWith = visit_With  # noqa: N815

    def visit_Call(self, node: ast.Call) -> None:  # noqa: N802
        in_context = self._uow_depth > 0 or self._whole_body_is_transactional
        if in_context and isinstance(node.func, ast.Name) and not self._is_marked(node.lineno):
            callee = resolve(self._index, self._relpath, node.func.id)
            # A terminating guard is not a join, including through relays within
            # the existing MAX_CALL_DEPTH ceiling; this is not arbitrary-depth proof.
            required = self._index.terminal_rollback if _hands_over_transaction(node) else None
            chain = opening_chain(self._index, callee, MAX_CALL_DEPTH - 1, through=required) if callee else None
            if chain:
                self.violations.append((self._relpath, self._enclosing_def, node.func.id))
        self.generic_visit(node)

    def _is_marked(self, lineno: int) -> bool:
        """A reason-carrying opt-out on the site's own line or the one above it."""
        for candidate in (lineno - 1, lineno - 2):
            if 0 <= candidate < len(self._lines) and _MARKER.search(self._lines[candidate]):
                return True
        return False


def find_violations(sources: dict[str, str]) -> list[Violation]:
    index = build_index(sources)
    return collect_visitor_violations(index.trees, lambda relpath: _NestedUnitTracker(index, relpath))


# ---------------------------------------------------------------------------
# The guard
# ---------------------------------------------------------------------------


def test_no_helper_opens_a_second_unit_of_work():
    """Both directions in one assertion: new violations AND entries the allowlist
    outlived. The shared helper is the only form that reports a stale entry as
    loudly as a new one (test_architecture_no_handrolled_allowlist_diff.py)."""
    assert_violations_match_allowlist(
        set(find_violations(read_source_roots(SCAN_ROOTS))),
        ALLOWLIST,
        fix_hint=(
            "get_db_session() hands back the THREAD-SCOPED session, with no nesting refcount. A "
            "second unit of work opened while one is already open commits the outer unit's "
            "in-flight writes, then closes the session out from under it — and on a preview branch "
            "its rollback discards the outer unit's writes too.\n"
            "  join the caller's unit:   def helper(..., uow: SomeUoW)      — the prkv.16 fix\n"
            "  optional join:            if uow is None: uow = stack.enter_context(SomeUoW(...))\n"
            "                            (src/core/tools/creatives/_assignments.py is the exemplar)\n"
            "If the site genuinely must stay, mark it: # structural-guard: nested-unit-of-work - <why>"
        ),
    )


def test_scan_scope_is_pinned():
    """A guard that quietly narrows its own scope reports clean for the wrong reason."""
    assert SCAN_ROOTS == ("src",)
    for root in SCAN_ROOTS:
        assert (REPO_ROOT / root).is_dir(), f"{root} does not exist — the scan would silently cover nothing"


def test_call_depth_is_pinned():
    """Shrinking the depth is the cheapest way to make this guard stop seeing things.

    The violation set was measured identical at 1, 2, 3 and 5 hops, so the value
    is not load-bearing for today's tree — but a future indirection would hide
    behind a silently lowered bound.
    """
    assert MAX_CALL_DEPTH == 3


def test_the_unit_of_work_base_still_exists():
    """The guard must not pin an API that has been renamed out from under it."""
    from src.core.database.repositories.uow import CreativeUoW

    assert CreativeUoW.__name__.endswith("UoW"), (
        "The *UoW naming convention this guard matches on has changed — _opens_unit_of_work "
        "would silently match nothing and the whole scan would report clean."
    )


def test_every_allowlist_entry_names_a_real_file():
    """A path typo would silently retire an entry AND hide the violation behind it."""
    for path, _, _ in sorted(ALLOWLIST):
        assert (REPO_ROOT / path).is_file(), f"allowlisted path {path} does not exist"


class TestDetectorMetaTests:
    """The detector must catch what it claims, and not what it does not."""

    # A minimal two-module world: the real resolution path (an import from a
    # sibling module) is exercised, not a single-file shortcut.
    CALLEE_OPENS = "from src.core.database.repositories.uow import CreativeUoW\n\ndef helper(tenant):\n    with CreativeUoW(tenant) as uow:\n        uow.creatives.create(1)\n"
    CALLEE_JOINS = "def helper(tenant, uow):\n    uow.creatives.create(1)\n"

    def _violations(self, caller_src: str, callee_src: str = CALLEE_OPENS) -> list[Violation]:
        return find_violations({"src/pkg/caller.py": caller_src, "src/pkg/callee.py": callee_src})

    # ── clause A: a call made while a unit is lexically open ──────────────

    def test_flags_a_call_inside_an_open_unit_to_a_function_that_opens_its_own(self):
        """GH #1644 in miniature — the site this guard was measured against."""
        src = (
            "from src.pkg.callee import helper\n"
            "\n"
            "def outer(tenant):\n"
            "    with MediaBuyUoW(tenant) as uow:\n"
            "        helper(tenant)\n"
        )
        assert self._violations(src) == [("src/pkg/caller.py", "outer", "helper")]

    def test_flags_a_call_inside_a_unit_entered_on_an_exit_stack(self):
        """sync_creatives acquires its unit this way, so a with-item-only check misses it."""
        src = (
            "from src.pkg.callee import helper\n"
            "\n"
            "def outer(tenant):\n"
            "    with ExitStack() as stack:\n"
            "        uow = stack.enter_context(CreativeUoW(tenant))\n"
            "        helper(tenant)\n"
        )
        assert self._violations(src) == [("src/pkg/caller.py", "outer", "helper")]

    def test_flags_the_prkv16_shape_if_it_is_reintroduced(self):
        """The exact revert of the change this guard was written for: put the
        workflow-step helper back on its own WorkflowUoW while sync_creatives
        calls it from inside the CreativeUoW it owns."""
        callee = "def _create_sync_workflow_steps(creatives, tenant):\n    with WorkflowUoW(tenant) as uow:\n        uow.workflows.create_step(1)\n"
        src = (
            "from src.pkg.callee import _create_sync_workflow_steps\n"
            "\n"
            "def _sync_creatives_impl(tenant):\n"
            "    with ExitStack() as stack:\n"
            "        uow = stack.enter_context(CreativeUoW(tenant))\n"
            "        _create_sync_workflow_steps(creatives=[], tenant=tenant)\n"
        )
        assert self._violations(src, callee) == [
            ("src/pkg/caller.py", "_sync_creatives_impl", "_create_sync_workflow_steps")
        ]

    def test_flags_a_call_reached_through_one_hop_of_indirection(self):
        """Wrapping the opener in a thin passthrough must not launder it."""
        callee = (
            "def helper(tenant):\n"
            "    with CreativeUoW(tenant) as uow:\n"
            "        uow.creatives.create(1)\n"
            "\n"
            "def passthrough(tenant):\n"
            "    return helper(tenant)\n"
        )
        src = (
            "from src.pkg.callee import passthrough\n"
            "\n"
            "def outer(tenant):\n"
            "    with MediaBuyUoW(tenant) as uow:\n"
            "        passthrough(tenant)\n"
        )
        assert self._violations(src, callee) == [("src/pkg/caller.py", "outer", "passthrough")]

    def test_flags_a_call_moved_into_a_nested_closure(self):
        """A nested def declares no parameters of its own — it closes over the
        enclosing unit — so resetting transactional state on entering one would
        make "wrap it in a def" a one-line evasion."""
        src = (
            "from src.pkg.callee import helper\n"
            "\n"
            "def outer(tenant, uow):\n"
            "    def _inner():\n"
            "        helper(tenant)\n"
            "    _inner()\n"
        )
        assert ("src/pkg/caller.py", "_inner", "helper") in self._violations(src)

    # ── clause B: the enclosing function was handed a transaction ─────────

    def test_flags_a_call_from_a_function_that_was_handed_a_session(self):
        """The clause that found the delivery-webhook scheduler: no `with` block
        is in sight — the caller two frames up holds the session open and passes
        it down."""
        src = (
            "from src.pkg.callee import helper\n"
            "\n"
            "def report(media_buy, session):\n"
            "    helper(media_buy.tenant_id)\n"
            "    session.scalar(stmt)\n"
        )
        assert self._violations(src) == [("src/pkg/caller.py", "report", "helper")]

    # ── clause C: handed a transaction, opens its own anyway ──────────────

    def test_flags_a_function_that_receives_a_uow_and_opens_its_own_unit(self):
        """The definition-site pin for prkv.16's fix."""
        src = (
            "def _create_sync_workflow_steps(creatives, tenant, uow: CreativeUoW):\n"
            "    with WorkflowUoW(tenant) as own:\n"
            "        own.workflows.create_step(1)\n"
        )
        assert self._violations(src) == [
            ("src/pkg/caller.py", "_create_sync_workflow_steps", "opens WorkflowUoW(tenant)")
        ]

    def test_does_not_flag_the_optional_join_shape(self):
        """_assignments.py:88-91 — own a unit only when not given one."""
        src = (
            "def _process_assignments(tenant, uow=None):\n"
            "    with ExitStack() as stack:\n"
            "        if uow is None:\n"
            "            uow = stack.enter_context(CreativeUoW(tenant))\n"
            "        uow.creatives.assign(1)\n"
        )
        assert self._violations(src) == []

    def test_does_not_flag_the_conditional_expression_join_shape(self):
        """blueprints/creatives.py — the same decision written as an IfExp."""
        src = (
            "def _review(tenant, db_session=None):\n"
            "    cm = AdminCreativeUoW(tenant) if db_session is None else contextlib.nullcontext()\n"
            "    with cm as uow:\n"
            "        pass\n"
        )
        assert self._violations(src) == []

    # ── negatives: the sanctioned forms and the ordinary ones ─────────────

    def test_does_not_flag_a_call_that_hands_the_callee_the_open_unit(self):
        """The prkv.16 fix itself: `_create_sync_workflow_steps(..., uow=uow)`."""
        src = (
            "from src.pkg.callee import helper\n"
            "\n"
            "def outer(tenant):\n"
            "    with CreativeUoW(tenant) as uow:\n"
            "        helper(tenant, uow=uow)\n"
        )
        assert self._violations(src, self.CALLEE_JOINS) == []

    def test_does_not_flag_a_call_that_hands_over_a_bare_session(self):
        """`_ai_review_creative_impl(db_session=uow.session)` — same handover, other name."""
        src = (
            "from src.pkg.callee import helper\n"
            "\n"
            "def outer(tenant):\n"
            "    with AdminCreativeUoW(tenant) as uow:\n"
            "        helper(tenant, db_session=uow.session)\n"
        )
        assert self._violations(src, self.CALLEE_JOINS) == []

    def test_does_not_flag_a_call_after_the_unit_closes(self):
        """Sequential units in one request path are normal — `_audit_log_sync` runs
        after sync_creatives' ExitStack exits, and is a separate question
        (salesagent-lslut), not a nested unit."""
        src = (
            "from src.pkg.callee import helper\n"
            "\n"
            "def outer(tenant):\n"
            "    with CreativeUoW(tenant) as uow:\n"
            "        uow.creatives.create(1)\n"
            "    helper(tenant)\n"
        )
        assert self._violations(src) == []

    def test_does_not_flag_a_callee_that_opens_nothing(self):
        src = (
            "from src.pkg.callee import helper\n"
            "\n"
            "def outer(tenant):\n"
            "    with CreativeUoW(tenant) as uow:\n"
            "        helper(tenant, uow)\n"
        )
        assert self._violations(src, "def helper(tenant, uow):\n    uow.creatives.create(1)\n") == []

    def test_does_not_flag_a_same_named_function_in_an_unimported_module(self):
        """Resolution is by import, not by bare name. Matching names alone was
        measured first and returned ten hits where this returns two."""
        src = "def outer(tenant):\n    with CreativeUoW(tenant) as uow:\n        helper(tenant)\n"
        assert self._violations(src) == []

    def test_respects_a_reason_carrying_marker(self):
        src = (
            "from src.pkg.callee import helper\n"
            "\n"
            "def outer(tenant):\n"
            "    with MediaBuyUoW(tenant) as uow:\n"
            "        # structural-guard: nested-unit-of-work - callee runs on its own engine\n"
            "        helper(tenant)\n"
        )
        assert self._violations(src) == []

    def test_a_bare_marker_without_a_reason_does_not_silence_the_site(self):
        src = (
            "from src.pkg.callee import helper\n"
            "\n"
            "def outer(tenant):\n"
            "    with MediaBuyUoW(tenant) as uow:\n"
            "        # structural-guard: nested-unit-of-work\n"
            "        helper(tenant)\n"
        )
        assert self._violations(src) == [("src/pkg/caller.py", "outer", "helper")]

    @pytest.mark.parametrize("form", KNOWN_UNCOVERED)
    def test_known_uncovered_dispatch_forms_are_declared_not_caught(self, form: str):
        """Pins resolution's edge honestly.

        These DO reach a unit-opening function and this guard does NOT follow
        them. The assertion exists so the gap is a stated limitation rather than
        a silent one — widen ``resolve`` when one of them shows up in production.
        """
        src = f"def outer(tenant):\n    with CreativeUoW(tenant) as uow:\n        {form}\n"
        assert self._violations(src) == [], (
            f"{form} is now resolved — move it out of KNOWN_UNCOVERED and into the coverage claim"
        )


class TestGuardIsNotVacuous:
    """The measurement that makes the whole guard meaningful, run against the
    REAL tree rather than a synthetic snippet: a lexical-only detector grades
    NOTHING here, and this one does not."""

    def test_a_lexically_nested_with_uow_detector_would_find_nothing(self):
        """The prkv.16 disease scan's headline number, re-measured live.

        If this ever fails, someone has written a plainly nested unit of work
        and clause A's call-graph machinery was not what caught it — good news,
        but the docstring's justification for the machinery needs revisiting.
        """
        nested = []
        for relpath, text in read_source_roots(SCAN_ROOTS).items():
            try:
                tree = ast.parse(text, filename=relpath)
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if not isinstance(node, ast.With | ast.AsyncWith):
                    continue
                if not any(_opens_unit_of_work(i.context_expr) for i in node.items):
                    continue
                for stmt in node.body:
                    for sub in ast.walk(stmt):
                        if isinstance(sub, ast.With | ast.AsyncWith) and any(
                            _opens_unit_of_work(i.context_expr) for i in sub.items
                        ):
                            nested.append(f"{relpath}:{sub.lineno}")
        assert nested == [], (
            "A lexically nested `with UoW(...)` now exists: " + ", ".join(nested) + ". Fix it, then "
            "update this guard's docstring — the claim that a lexical detector grades zero no longer holds."
        )


class TestTerminalRolledBackSessionPath:
    """An ended caller transaction is distinct from a still-open lexical unit."""

    SOURCE = (
        "from sqlalchemy.orm import Session\n"
        "from src.pkg.callee import helper\n"
        "def guard(tenant, db_session: Session):\n"
        "    try:\n"
        "        yield\n"
        "    except Exception:\n"
        "        db_session.rollback()\n"
        "        with helper(tenant):\n"
        "            raise\n"
        "        raise\n"
    )

    def _violations(self, source: str) -> list[Violation]:
        return find_violations({"src/pkg/caller.py": source, "src/pkg/callee.py": TestDetectorMetaTests.CALLEE_OPENS})

    def test_terminal_failure_opens_its_unit_after_releasing_the_only_session(self):
        assert self._violations(self.SOURCE) == []

    def test_every_received_session_must_be_released(self):
        source = self.SOURCE.replace("db_session: Session", "db_session: Session, other_session: Session").replace(
            "        db_session.rollback()\n", "        db_session.rollback()\n        other_session.rollback()\n"
        )
        assert self._violations(source) == []

    @pytest.mark.parametrize(
        ("old", "new"),
        [
            ("        db_session.rollback()\n", ""),
            ("db_session.rollback()", "other.rollback()"),
            ("        db_session.rollback()", "        if ready:\n            db_session.rollback()"),
            ("db_session: Session", "db_session: Session, other_session: Session"),
            ("    try:\n", "    alias = db_session\n    try:\n"),
            ("        with helper", "        consume(db_session)\n        with helper"),
            ("        with helper", "        db_session.begin()\n        with helper"),
            ("        with helper", "        db_session.scalar(stmt)\n        with helper"),
            ("        raise\n", "        return\n"),
            ("db_session: Session", "db_session"),
            ("        with helper(tenant)", "        with helper(load_tenant())"),
            ("        with helper(tenant)", "        with helper(job.tenant_id)"),
            ("    except Exception:", "    except Exception as db_session:"),
            ("    try:\n", "    import other as db_session\n    try:\n"),
        ],
        ids=[
            "missing-rollback",
            "wrong-session",
            "conditional-rollback",
            "partial-rollback",
            "aliased-session",
            "passed-session",
            "reopened-session",
            "reused-session",
            "nonterminal-handler",
            "untyped-handle",
            "work-before-opener",
            "lazy-orm-read-before-opener",
            "shadowed-except-handle",
            "rebound-import-handle",
        ],
    )
    def test_a_transaction_is_not_proven_ended(self, old, new):
        assert ("src/pkg/caller.py", "guard", "helper") in self._violations(self.SOURCE.replace(old, new))

    def test_rollback_does_not_close_an_enclosing_lexical_unit(self):
        lines = self.SOURCE.splitlines(keepends=True)
        source = "".join(lines[:3]) + "    with MediaBuyUoW(tenant):\n" + "".join("    " + s for s in lines[3:])
        assert ("src/pkg/caller.py", "guard", "helper") in self._violations(source)

    @pytest.mark.parametrize(
        "arguments", ["tenant, db_session", "tenant, session", "tenant, uow.session", "tenant, db_session=uow.session"]
    )
    def test_terminating_a_borrowed_transaction_is_not_joining_a_real_unit(self, arguments):
        callee = TestDetectorMetaTests.CALLEE_OPENS + self.SOURCE.replace("from src.pkg.callee import helper\n", "")
        caller = (
            "from src.pkg.callee import guard\n"
            "def outer(tenant, db_session, session):\n"
            "    with MediaBuyUoW(tenant) as uow:\n"
            f"        with guard({arguments}):\n"
            "            yield\n"
        )
        assert ("src/pkg/caller.py", "outer", "guard") in find_violations(
            {"src/pkg/caller.py": caller, "src/pkg/callee.py": callee}
        )

    def test_handing_a_session_through_a_relay_cannot_join_a_terminating_guard(self):
        callee = (
            TestDetectorMetaTests.CALLEE_OPENS
            + self.SOURCE.replace("from src.pkg.callee import helper\n", "")
            + "def relay(tenant, connection):\n"
            "    with guard(tenant, connection):\n"
            "        yield\n"
        )
        caller = (
            "from src.pkg.callee import relay\n"
            "def outer(tenant):\n"
            "    with MediaBuyUoW(tenant) as uow:\n"
            "        with relay(tenant, uow.session):\n"
            "            yield\n"
        )
        assert ("src/pkg/caller.py", "outer", "relay") in find_violations(
            {"src/pkg/caller.py": caller, "src/pkg/callee.py": callee}
        )

    def test_an_ordinary_opener_branch_cannot_hide_a_terminating_branch(self):
        callee = (
            TestDetectorMetaTests.CALLEE_OPENS.replace("helper", "a_plain")
            + self.SOURCE.replace("from src.pkg.callee import helper\n", "")
            .replace("def guard(", "def z_guard(")
            .replace("with helper(", "with a_plain(")
            + "def relay(tenant, connection, choose=False):\n"
            "    if choose:\n"
            "        with a_plain(tenant):\n"
            "            yield\n"
            "    else:\n"
            "        with z_guard(tenant, connection):\n"
            "            yield\n"
        )
        caller = (
            "from src.pkg.callee import relay\n"
            "def outer(tenant):\n"
            "    with MediaBuyUoW(tenant) as uow:\n"
            "        with relay(tenant, uow.session):\n"
            "            yield\n"
        )
        assert ("src/pkg/caller.py", "outer", "relay") in find_violations(
            {"src/pkg/caller.py": caller, "src/pkg/callee.py": callee}
        )

    def test_a_revisited_optional_opener_after_terminal_rollback_is_a_new_search_phase(self):
        callee = (
            "from src.core.database.repositories.uow import CreativeUoW\n"
            "def a_optional(tenant, connection=None):\n"
            "    if connection is None:\n"
            "        with CreativeUoW(tenant):\n"
            "            yield\n"
            "    else:\n"
            "        with z_guard(tenant, connection):\n"
            "            yield\n"
            + self.SOURCE.replace("from src.pkg.callee import helper\n", "")
            .replace("def guard(", "def z_guard(")
            .replace("with helper(", "with a_optional(")
        )
        caller = (
            "from src.pkg.callee import a_optional\n"
            "def outer(tenant):\n"
            "    with MediaBuyUoW(tenant) as uow:\n"
            "        with a_optional(tenant, uow.session):\n"
            "            yield\n"
        )
        sources = {"src/pkg/caller.py": caller, "src/pkg/callee.py": callee}
        assert ("src/pkg/caller.py", "outer", "a_optional") in find_violations(sources)
        index = build_index(sources)
        assert opening_chain(index, "src/pkg/callee.py::a_optional", 2, through=index.terminal_rollback) == [
            "src/pkg/callee.py::a_optional",
            "src/pkg/callee.py::z_guard",
            "src/pkg/callee.py::a_optional",
        ]
        assert opening_chain(index, "src/pkg/callee.py::a_optional", 2) == ["src/pkg/callee.py::a_optional"]
        assert opening_chain(index, "src/pkg/callee.py::a_optional", 2, through=None) == [
            "src/pkg/callee.py::a_optional"
        ]

    @pytest.mark.parametrize("through", [None, frozenset(), frozenset({"missing"})])
    def test_recursion_without_an_opener_terminates_in_either_phase(self, through):
        index = build_index({"src/pkg/cycle.py": "def a():\n    b()\ndef b():\n    a()\n"})
        assert opening_chain(index, "src/pkg/cycle.py::a", MAX_CALL_DEPTH, through=through) is None
        assert opening_chain(index, "src/pkg/cycle.py::missing", MAX_CALL_DEPTH, through=through) is None

    def test_an_ordinary_optional_join_stays_valid_directly_and_through_a_relay(self):
        callee = (
            "def helper(tenant, uow=None):\n"
            "    with ExitStack() as stack:\n"
            "        if uow is None:\n"
            "            uow = stack.enter_context(CreativeUoW(tenant))\n"
            "        yield uow\n"
            "def relay(tenant, uow=None):\n"
            "    with helper(tenant, uow=uow):\n"
            "        yield\n"
        )
        for target in ("helper", "relay"):
            caller = (
                f"from src.pkg.callee import {target}\n"
                "def outer(tenant):\n"
                "    with MediaBuyUoW(tenant) as uow:\n"
                f"        with {target}(tenant, uow=uow):\n"
                "            yield\n"
            )
            assert find_violations({"src/pkg/caller.py": caller, "src/pkg/callee.py": callee}) == []

    def test_the_wrapper_remains_a_transitive_opener_for_its_callers(self):
        callee = TestDetectorMetaTests.CALLEE_OPENS + self.SOURCE.replace("from src.pkg.callee import helper\n", "")
        caller = (
            "from src.pkg.callee import guard\n"
            "def outer(tenant, borrowed):\n"
            "    with MediaBuyUoW(tenant):\n"
            "        with guard(tenant, borrowed):\n"
            "            yield\n"
        )
        assert ("src/pkg/caller.py", "outer", "guard") in find_violations(
            {"src/pkg/caller.py": caller, "src/pkg/callee.py": callee}
        )
