"""Contract tests for shared structural-guard helpers (PAT-01, PR 4 of #1234)."""

from __future__ import annotations

import ast
import warnings
from pathlib import Path

import pytest

from tests.unit._architecture_helpers import (
    REPOSITORIES_DIR,
    SELECT_CHAIN_METHODS,
    SELECT_FILTER_METHODS,
    SelectCall,
    assert_anchor_consistency,
    assert_violations_match_allowlist,
    call_callee_name,
    classes_mapping,
    constructed_classes,
    extract_select_calls,
    filtered_columns,
    fold_name,
    imported_object,
    in_data_access_layer,
    inside_function,
    iter_call_expressions,
    iter_constructions,
    iter_git_tracked_files,
    iter_imported_calls,
    iter_queries,
    iter_scopes,
    mapped,
    models_constructed_by,
    module_function,
    orm_references,
    postgres_image_ref,
    postgres_tag_pattern_map,
    query_bindings,
    rel,
    scan_rows,
    scan_src,
    scope_bindings,
    scope_bound_names,
    scope_nodes,
    select_chain,
    select_entity,
    statement_entity,
    statement_root,
    uv_version_pattern_map,
)

_ITER_CALL_SOURCE = """
f()
g.h()
other.i()

def inner():
    inner_call()
"""


@pytest.mark.arch_guard
def test_iter_call_expressions_yields_all_calls_unfiltered() -> None:
    tree = ast.parse(_ITER_CALL_SOURCE)
    calls = list(iter_call_expressions(tree))
    assert len(calls) == 4


@pytest.mark.arch_guard
def test_iter_call_expressions_filters_by_name() -> None:
    tree = ast.parse(_ITER_CALL_SOURCE)
    f_calls = list(iter_call_expressions(tree, name="f"))
    assert len(f_calls) == 1
    assert isinstance(f_calls[0].func, ast.Name)
    assert f_calls[0].func.id == "f"

    h_calls = list(iter_call_expressions(tree, name="h"))
    assert len(h_calls) == 1
    assert isinstance(h_calls[0].func, ast.Attribute)
    assert h_calls[0].func.attr == "h"


@pytest.mark.arch_guard
def test_iter_call_expressions_name_matches_bare_and_attribute() -> None:
    tree = ast.parse("h()\nx.h()")
    h_calls = list(iter_call_expressions(tree, name="h"))
    assert len(h_calls) == 2


@pytest.mark.arch_guard
def test_iter_call_expressions_subtree_scope() -> None:
    tree = ast.parse(_ITER_CALL_SOURCE)
    inner_func = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef))
    calls = list(iter_call_expressions(inner_func))
    assert len(calls) == 1
    assert isinstance(calls[0].func, ast.Name)
    assert calls[0].func.id == "inner_call"


_SCOPE_SOURCE = """
from sqlalchemy import select
from src.core.database.models import User

def f(p):
    a = select(User)
    a = a.where(User.email == "x")
    b = 1
    b += 1
    for c in p:
        pass
    (d, e) = p
    g = [h for h in p]

    def inner():
        pass
"""


def _function(tree: ast.Module) -> ast.FunctionDef:
    return next(node for node in tree.body if isinstance(node, ast.FunctionDef))


@pytest.mark.arch_guard
def test_scope_bindings_keeps_only_names_bound_by_plain_assignment() -> None:
    func = _function(ast.parse(_SCOPE_SOURCE))
    bindings = scope_bindings(func)
    assert set(bindings) == {"a", "g"}  # b: +=; c: for target; d, e: unpacking; p: parameter
    assert len(bindings["a"]) == 2  # both assignments, in source order
    assert scope_bound_names(func) == {"p", "a", "b", "c", "d", "e", "g", "inner"}  # h is the comprehension's


@pytest.mark.arch_guard
def test_scope_nodes_yields_a_nested_scope_without_entering_it() -> None:
    func = _function(ast.parse(_SCOPE_SOURCE))
    nodes = list(scope_nodes(func))
    assert any(isinstance(node, ast.ListComp) for node in nodes)
    assert any(isinstance(node, ast.FunctionDef) for node in nodes)
    assert sum(isinstance(node, ast.Pass) for node in nodes) == 1  # the for body, not inner's
    comprehension = next(node for node in nodes if isinstance(node, ast.ListComp))
    assert scope_bound_names(comprehension) == {"h"}


@pytest.mark.arch_guard
def test_select_entity_resolves_by_import_and_never_by_spelling() -> None:
    source = (
        "from sqlalchemy import select as sa_select\n"
        "from src.core.database.models import User as DBUser\n"
        "from src.core.schemas import Product\n"
        "import src.core.database.models as models\n"
        "from src.core.database import models as m\n"
        "sa_select(DBUser)\n"
        "sa_select(DBUser.email)\n"
        "sa_select(Product)\n"
        "sa_select(models.User)\n"
        "sa_select(m.User.email)\n"
        "sa_select(m.UserRole)\n"
        "sa_select(func.count())\n"
        "select(DBUser)\n"
    )
    tree = ast.parse(source)
    bindings = query_bindings(tree, "src/x.py")
    calls = [stmt.value for stmt in tree.body if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)]
    assert [select_entity(call, bindings) for call in calls] == [
        "User",
        "User",
        None,  # a Pydantic namesake
        "User",  # the models module, imported as a module
        "User",  # ...and from its package
        None,  # a name models.py exports that no mapper maps
        None,
        None,  # select is not SQLAlchemy's here
    ]


@pytest.mark.arch_guard
def test_statement_entity_answers_for_each_statement_root() -> None:
    """A row per statement root ``statement_root`` accepts, the class ``statement_entity`` reads off
    it, and the class ``orm_references`` gives the same node: one answer, read two ways."""
    source = (
        "from sqlalchemy import select\n"
        "from src.core.database.models import User\n"
        "import src.core.database.models as models\n"
        "select(User)\n"
        "select(User.email)\n"
        "select(models.User)\n"
        "select(func.count())\n"
        "session.query(User)\n"
        "session.query(User.email)\n"
        "session.query(models.User.email)\n"
        "session.query()\n"
        "sa.select(User)\n"
        "wrap(User)\n"
    )
    tree = ast.parse(source)
    bindings = query_bindings(tree, "src/x.py")
    references = orm_references(tree, "src/x.py")

    def read(expr: ast.expr) -> tuple[bool, str | None, str | None]:
        root = statement_root(expr, bindings)
        return (
            root is not None,
            statement_entity(root, bindings) if root is not None else None,
            references.get(id(expr)),
        )

    assert [read(stmt.value) for stmt in tree.body if isinstance(stmt, ast.Expr)] == [
        (True, "User", "User"),
        (True, "User", "User"),  # a column projection addresses its class
        (True, "User", "User"),  # through the models module
        (True, None, None),  # a statement on no mapped class
        (True, "User", "User"),  # the legacy <session>.query(M)
        (True, "User", "User"),
        (True, "User", "User"),
        (True, None, None),
        (False, None, None),  # not a statement root: unresolved, never guessed
        (False, None, None),
    ]


_IMPORT_SCOPES_SOURCE = """
from src.core.schemas import Product
from src.core.database.models import Product, User

def f():
    from src.core.database.models import Tenant
    from src.core.schemas import User
    return Tenant, User, Product

def g():
    return Tenant, User, Product
"""


@pytest.mark.arch_guard
def test_an_import_binds_the_scope_that_holds_it() -> None:
    """An import inside ``f`` binds ``f`` alone, as Python binds it: its ORM class does not
    resolve in ``g``, and a non-ORM import of a module-level model's name shadows it in ``f``
    only. A name the module imports from two places resolves to nothing anywhere."""
    tree = ast.parse(_IMPORT_SCOPES_SOURCE)
    references = orm_references(tree, "src/x.py")
    returned = {
        function.name: [references.get(id(name)) for name in statement.value.elts]
        for function in tree.body
        if isinstance(function, ast.FunctionDef)
        and isinstance(statement := function.body[-1], ast.Return)
        and isinstance(statement.value, ast.Tuple)
    }
    assert returned == {"f": ["Tenant", None, None], "g": [None, "User", None]}


@pytest.mark.arch_guard
def test_query_bindings_drops_a_name_the_module_rebinds() -> None:
    source = (
        "from sqlalchemy import select\n"
        "from src.core.database.models import Tenant, User\n"
        "def select(x):\n    return x\n"
        "User = 1\n"
    )
    bindings = query_bindings(ast.parse(source), "src/x.py")
    assert bindings.select == frozenset()
    assert bindings.orm == {"Tenant": "Tenant"}


@pytest.mark.arch_guard
def test_select_chain_crosses_only_the_named_methods() -> None:
    chain = ast.parse("select(User).where(a).with_only_columns(b).order_by(c).limit(1)", mode="eval").body
    base, calls = select_chain(chain, SELECT_CHAIN_METHODS)
    assert [call_callee_name(call) for call in calls] == ["limit", "order_by"]  # outermost first
    assert call_callee_name(base) == "with_only_columns"  # not a chain method: the walk stops

    chain = ast.parse("stmt.order_by(c).where(a)", mode="eval").body
    base, calls = select_chain(chain, SELECT_FILTER_METHODS)
    assert [call_callee_name(call) for call in calls] == ["where"]
    assert call_callee_name(base) == "order_by"


_SCOPES_SOURCE = """
from sqlalchemy import select
from src.core.database.models import User

def f(select):
    g = lambda: select(User)

class K:
    User = 1

    def m(self):
        return select(User)
"""


@pytest.mark.arch_guard
def test_iter_scopes_shadows_through_enclosing_functions_but_not_class_bodies() -> None:
    tree = ast.parse(_SCOPES_SOURCE)
    views = {
        getattr(scope.node, "name", type(scope.node).__name__): scope.bindings
        for scope in iter_scopes(tree, "src/x.py")
    }
    assert list(views) == ["Module", "f", "Lambda", "K", "m"]  # the module first, then source order
    assert views["Module"].select == {"select"} and views["Module"].orm == {"User": "User"}
    assert views["f"].select == frozenset()  # a parameter shadows the import...
    assert views["Lambda"].select == frozenset()  # ...in every scope nested inside it
    assert views["K"].orm == {}  # a class body binds User for itself...
    assert views["m"].orm == {"User": "User"} and views["m"].select == {"select"}  # ...not for its methods


_FUNCTIONS_SOURCE = """
x = [y for y in ()]

class K:
    k = lambda: 1

    def m(self):
        return [lambda: n for n in ()]

@decorate(lambda: 0)
async def f(a=lambda: 0):
    class L:
        pass

    def g():
        return (h for h in ())
"""


@pytest.mark.arch_guard
def test_iter_scopes_names_the_function_that_holds_each_scope() -> None:
    """A ``def`` names itself; any other scope, the innermost ``def`` around it, else ``<module>``.

    The rule is ``enclosing_function``, which ``walk_with_enclosing_function`` applies per node.
    """
    tree = ast.parse(_FUNCTIONS_SOURCE)
    scopes = list(iter_scopes(tree, "src/x.py"))
    assert [(getattr(scope.node, "name", type(scope.node).__name__), scope.function) for scope in scopes] == [
        ("Module", "<module>"),
        ("ListComp", "<module>"),
        ("K", "<module>"),  # a class body is not a function
        ("Lambda", "<module>"),
        ("m", "m"),
        ("ListComp", "m"),
        ("Lambda", "m"),
        ("f", "f"),
        ("Lambda", "f"),  # the default
        ("L", "f"),
        ("g", "g"),
        ("GeneratorExp", "g"),
        ("Lambda", "f"),  # the decorator
    ]
    # The holder is the def the name comes from, else the module: K.m's own def for the scopes it holds.
    assert all((scope.holder is tree) == (scope.function == "<module>") for scope in scopes)
    assert {scope.holder.name for scope in scopes if scope.function == "m"} == {"m"}


@pytest.mark.arch_guard
def test_orm_references_resolves_names_and_selects_per_scope() -> None:
    tree = ast.parse(_SCOPES_SOURCE)
    references = orm_references(tree, "src/x.py")
    calls = {
        getattr(scope.node, "name", type(scope.node).__name__): next(
            n for n in scope_nodes(scope.node) if isinstance(n, ast.Call)
        )
        for scope in iter_scopes(tree, "src/x.py")
        if any(isinstance(n, ast.Call) for n in scope_nodes(scope.node))
    }
    assert references.get(id(calls["m"])) == "User"  # select(User) in the method
    assert id(calls["Lambda"]) not in references  # select is the enclosing function's parameter
    assert references.get(id(calls["Lambda"].args[0])) == "User"  # ...while User itself still resolves
    assert all(isinstance(node, (ast.Name, ast.Call)) for node in ast.walk(tree) if id(node) in references)


_IMPORTED_CALLS_SOURCE = """
import contextlib
from src.core.database.repositories.uow import AdminCreativeUoW as CreativeUoW

def constructs(tenant_id):
    with CreativeUoW(tenant_id) as uow:
        return [CreativeUoW(t) for t in (tenant_id,)]

def names_it(tenant_id):
    # CreativeUoW(tenant_id)
    "CreativeUoW(tenant_id)"
    return CreativeUoW

def shadows_it(CreativeUoW, tenant_id):
    return CreativeUoW(tenant_id)

def imports_its_own():
    from src.core.database.repositories.media_buy import MediaBuyRepository
    return MediaBuyRepository(None, "t")

def sees_no_local_import():
    return MediaBuyRepository(None, "t")

def calls_through_a_module():
    return contextlib.nullcontext()
"""


@pytest.mark.arch_guard
def test_iter_imported_calls_resolves_a_callee_through_its_own_scopes_imports() -> None:
    """A call counts when its callee is a bare name its own scope binds by import: the alias
    resolves to what it imports, a comprehension is held by its function, and a name in a
    comment or a string, a bare reference, a parameter of the same name, another function's
    local import and an attribute callee are no imported call."""
    tree = ast.parse(_IMPORTED_CALLS_SOURCE)
    uow = "src.core.database.repositories.uow.AdminCreativeUoW"
    found = sorted((imported.function, imported.target) for imported in iter_imported_calls(tree, "src/x.py"))
    assert found == [
        ("constructs", uow),
        ("constructs", uow),
        ("imports_its_own", "src.core.database.repositories.media_buy.MediaBuyRepository"),
    ]


@pytest.mark.arch_guard
def test_imported_object_resolves_only_a_target_under_the_package() -> None:
    from src.core.database.repositories.media_buy import MediaBuyRepository

    package = "src.core.database.repositories"
    assert imported_object(f"{package}.media_buy.MediaBuyRepository", package) is MediaBuyRepository
    assert imported_object(f"{package}.MediaBuyRepository", package) is MediaBuyRepository  # the package's re-export
    assert imported_object(f"{package}.media_buy.NoSuchClass", package) is None
    # Not under the package: never imported, so a module that does not exist raises nothing.
    assert imported_object("no_such_package.module.Thing", package) is None


_CONSTRUCTIONS_SOURCE = """
from src.core.database import models
from src.core.database.models import AuditLog as DBLog
from src.core.schemas import Product

row = DBLog(operation="x")

def builds(tenant_id):
    return [models.Tenant(tenant_id=t) for t in (tenant_id,)]

def does_not_build(DBLog, session, other):
    Product(name="p")
    other.DBLog(operation="x")
    session.query(models.Tenant)
    return DBLog(operation="x")
"""


@pytest.mark.arch_guard
def test_iter_constructions_reads_the_mapped_class_a_call_constructs() -> None:
    """A construction is a call whose callee is a mapped class as the call's own scope binds
    it: an aliased import and ``models.M`` count, under the function that holds the call. A
    Pydantic namesake, another object's attribute, a query on the class and a parameter of
    the class's name construct nothing."""
    tree = ast.parse(_CONSTRUCTIONS_SOURCE)
    built = list(iter_constructions(tree, "src/x.py"))
    assert [(construction.model, construction.function) for construction in built] == [
        ("AuditLog", "<module>"),
        ("Tenant", "builds"),  # in a comprehension: held by the function around it
    ]
    assert [ast.unparse(construction.call.func) for construction in built] == ["DBLog", "models.Tenant"]
    assert built[0].holder is tree and built[1].holder.name == "builds"


_BUILDERS_SOURCE = """
from src.core.database import models
from src.core.database.models import AuditLog, Tenant as TenantRow, User

def builds(setup) -> TenantRow:
    return TenantRow(tenant_id=setup.tenant_id)

async def builds_async(setup) -> User:
    return User(email=setup.email)

def delegates(setup):
    row = builds(setup)
    def closure():
        return AuditLog(operation="x")
    return row, closure(), _helper(setup)

def _helper(setup):
    return models.Principal(name=setup.name), delegates

def calls_itself(setup):
    return calls_itself(setup) or User(email=setup.email)

def builds_nothing(User):
    return User(email="x")

class Holder:
    def builds(self):
        return AuditLog(operation="y")

NOT_A_FUNCTION = User
"""


@pytest.mark.arch_guard
def test_models_constructed_by_follows_the_module_functions_a_named_function_calls() -> None:
    """Known-bad input for the guards that ask which rows a named function builds: a ``def``
    and an ``async def`` both answer, a construction in a closure counts for the function
    around it, and a module-level function it calls is followed, a cycle included. A method
    of the same name, a parameter of a class's name and a name bound to no function build
    nothing."""

    def built(function: str) -> frozenset[str]:
        return models_constructed_by(ast.parse(_BUILDERS_SOURCE), "src/x.py", function)

    assert built("builds") == {"Tenant"}
    assert built("builds_async") == {"User"}
    assert built("delegates") == {"Tenant", "AuditLog", "Principal"}
    assert built("_helper") == {"Principal"}
    assert built("calls_itself") == {"User"}
    assert built("builds_nothing") == frozenset()
    assert built("NOT_A_FUNCTION") == frozenset()
    assert built("Holder") == frozenset()
    assert built("no_such_name") == frozenset()

    tree = ast.parse(_BUILDERS_SOURCE)
    assert isinstance(module_function(tree, "builds"), ast.FunctionDef)
    assert isinstance(module_function(tree, "builds_async"), ast.AsyncFunctionDef)
    assert module_function(tree, "closure") is None and module_function(tree, "Holder") is None


_RECEIVER_SOURCE = """
from src.core.database.repositories.creative import CreativeRepository

def loads(session, tenant_id, ids, principal_id):
    return CreativeRepository(session, tenant_id).get_by_ids(ids, principal_id)

def loads_in_a_closure(session, tenant_id, ids, principal_id):
    def load():
        return CreativeRepository(session, tenant_id).get_by_ids(ids, principal_id)

    return load()

def constructs_only(session, tenant_id, ids):
    return CreativeRepository(session, tenant_id).admin_get_by_ids(ids)

def calls_it_on_a_parameter(CreativeRepository, session, ids, principal_id):
    return CreativeRepository(session, "t").get_by_ids(ids, principal_id)
"""


@pytest.mark.arch_guard
def test_constructed_classes_resolves_a_construction_by_import_inside_the_named_function() -> None:
    """Known-bad input for the guards that ask which repository a function reads through: the
    class's name in a comment or a string, a bare reference, a parameter of that name and
    another function's local import construct nothing, whatever the function's text contains.
    A construction inside a closure counts for the function around it, with *method* it counts
    only as that method's receiver, and a function no ``def`` names is refused."""
    from src.core.database.repositories.creative import CreativeRepository
    from src.core.database.repositories.media_buy import MediaBuyRepository
    from src.core.database.repositories.uow import AdminCreativeUoW

    def constructed(source: str, function: str, method: str | None = None) -> set[type]:
        package = "src.core.database.repositories"
        return constructed_classes(ast.parse(source), "src/x.py", function, package=package, method=method)

    assert constructed(_IMPORTED_CALLS_SOURCE, "constructs") == {AdminCreativeUoW}
    assert constructed(_IMPORTED_CALLS_SOURCE, "names_it") == set()
    assert constructed(_IMPORTED_CALLS_SOURCE, "shadows_it") == set()
    assert constructed(_IMPORTED_CALLS_SOURCE, "imports_its_own") == {MediaBuyRepository}
    assert constructed(_IMPORTED_CALLS_SOURCE, "sees_no_local_import") == set()

    assert constructed(_RECEIVER_SOURCE, "loads", "get_by_ids") == {CreativeRepository}
    assert constructed(_RECEIVER_SOURCE, "loads_in_a_closure", "get_by_ids") == {CreativeRepository}
    assert constructed(_RECEIVER_SOURCE, "constructs_only") == {CreativeRepository}
    assert constructed(_RECEIVER_SOURCE, "constructs_only", "get_by_ids") == set()
    assert constructed(_RECEIVER_SOURCE, "calls_it_on_a_parameter", "get_by_ids") == set()

    with pytest.raises(AssertionError, match="no function named 'renamed'"):
        constructed(_RECEIVER_SOURCE, "renamed")


_INSIDE_SOURCE = """
def f():
    def g():
        return in_the_closure()

    return [x for x in in_the_comprehension()]

class K:
    def f(self):
        return in_the_method()
"""


@pytest.mark.arch_guard
def test_inside_function_is_containment_and_refuses_a_name_no_function_has() -> None:
    """Everything a ``def`` holds is inside it, a nested ``def`` and a comprehension included;
    two functions of one name are both read unless a class narrows it; and a name no function
    has raises, so a guard cannot read a renamed function as an empty one."""
    tree = ast.parse(_INSIDE_SOURCE)

    def calls(inside: frozenset[int]) -> list[str | None]:
        return sorted(call_callee_name(call) for call in iter_call_expressions(tree) if id(call) in inside)

    assert calls(inside_function(tree, "f")) == ["in_the_closure", "in_the_comprehension", "in_the_method"]
    assert calls(inside_function(tree, "g")) == ["in_the_closure"]
    assert calls(inside_function(tree, "f", class_name="K")) == ["in_the_method"]
    with pytest.raises(AssertionError, match="no function named 'h' in the module"):
        inside_function(tree, "h")
    with pytest.raises(AssertionError, match="no function named 'g' in class K"):
        inside_function(tree, "g", class_name="K")


_FOLD_SOURCE = """
from sqlalchemy import select
from src.core.database.models import Creative, User

def f(c, cid, p, session):
    s = select(Creative).where(Creative.creative_id == cid)
    s = s.where(Creative.principal_id == p)
    s = wrap(s)
    t = select(User)
    t = t.order_by(User.email)
    u = t.where(User.is_active)
    if c:
        v = select(User)
    else:
        v = session.query(Creative)
    w = make()
    w = w.where(User.is_active)
    x = select(User)
    y = x.where(User.is_active)
    session.scalars(x.limit(1))
    x = x.order_by(User.email)
    session.scalars(x.limit(2))
    z = select(User)
    z = z.where(User.id.in_(z.offset(3)))
"""


@pytest.mark.arch_guard
def test_fold_name_folds_rebinds_in_source_order_and_marks_what_it_cannot_read() -> None:
    tree = ast.parse(_FOLD_SOURCE)
    (scope,) = [scope for scope in iter_scopes(tree, "src/x.py") if scope.node is not tree]
    assigned, view = scope_bindings(scope.node), scope.bindings

    def read(name: str) -> tuple[str, list[str | None], bool] | None:
        fold = fold_name(name, assigned, view)
        return fold and (ast.unparse(fold.root), [call_callee_name(call) for call in fold.calls], fold.opaque)

    assert read("s") == ("select(Creative)", ["where", "where"], True)  # wrap(s): the filters stand, opaque
    assert read("t") == ("select(User)", ["order_by"], False)
    assert read("u") == ("select(User)", ["where", "order_by"], False)  # folded through another name
    assert read("v") == ("session.query(Creative)", [], True)  # two statements: the last one, opaque
    assert read("w") is None  # no binding starts a statement
    # y was made from x before x was extended: a generative call leaves the earlier statement as
    # it was, so y holds none of x's later calls. It is opaque, since a loop could run the later
    # binding first.
    assert read("x") == ("select(User)", ["order_by"], False)
    assert read("y") == ("select(User)", ["where"], True)

    # A read bound to no name follows the same rule: the first ``x.limit`` is written before
    # ``x`` gains its ``order_by`` and holds none of it; the second holds it.
    reads = {
        ast.unparse(query.calls[0]): ([call_callee_name(call) for call in query.calls], query.opaque)
        for query in iter_queries(tree, "src/x.py")
        if query.calls and call_callee_name(query.calls[0]) == "limit"
    }
    assert reads == {"x.limit(1)": (["limit"], True), "x.limit(2)": (["limit", "order_by"], False)}

    # A read inside the value of a binding sees none of that binding: ``z.offset(3)`` is written
    # before the ``where`` that holds it is bound to ``z``.
    (nested,) = [
        query
        for query in iter_queries(tree, "src/x.py")
        if query.calls and call_callee_name(query.calls[0]) == "offset"
    ]
    assert ([call_callee_name(call) for call in nested.calls], nested.opaque) == (["offset"], True)
    assert read("z") == ("select(User)", ["where"], False)
    assert read("c") is None  # a parameter


_QUERIES_SOURCE = """
from sqlalchemy import select
from src.core.database.models import Creative, Tenant, User

def f(session, tid, cids, pid, email, sub):
    stmt = select(Creative).where(Creative.tenant_id == tid)
    stmt = stmt.where(Creative.creative_id.in_(cids))
    first = session.scalars(stmt.where(Creative.principal_id != pid)).first()
    joined = (
        select(User)
        .join(Tenant, (User.tenant_id == Tenant.tenant_id) & (Tenant.subdomain == sub))
        .where(User.email == email)
    )
    by_keyword = select(Tenant).join(User).filter_by(email=email)
    return session.query(User).filter_by(tenant_id=tid).order_by(User.email)
"""


@pytest.mark.arch_guard
def test_iter_queries_reads_each_query_once_and_filtered_columns_reads_its_filter_stages() -> None:
    """A row per query: an accumulator is one query on its fold, a chain on a folded name is
    the fold's calls with its own on top, and a legacy ``.query(M)`` is a query. Its columns are
    the ones a filter stage pins to a value: not a join's ON clause, not ``!=``, and a
    ``filter_by`` keyword on the entity ``filter_by`` reads (the joined one)."""
    tree = ast.parse(_QUERIES_SOURCE)
    rows = [
        (
            query.entity,
            [call_callee_name(call) for call in query.calls],
            sorted(filtered_columns(query)),
            query.opaque,
            query.function,
        )
        for query in iter_queries(tree, "src/x.py")
    ]
    creative = [("Creative", "creative_id"), ("Creative", "tenant_id")]
    assert rows == [
        ("Creative", ["where", "where"], creative, False, "f"),  # stmt, both bindings, once
        ("User", ["where", "join"], [("User", "email")], False, "f"),  # the ON clause filters nothing
        ("Tenant", ["filter_by", "join"], [("User", "email")], False, "f"),
        ("Creative", ["where", "where", "where"], creative, False, "f"),  # stmt.where(...): != pins nothing
        ("User", ["order_by", "filter_by"], [("User", "tenant_id")], False, "f"),
    ]
    assert {query.holder for query in iter_queries(tree, "src/x.py")} == {tree.body[-1]}  # f's own def


@pytest.mark.arch_guard
def test_mapped_refuses_a_name_no_mapper_maps() -> None:
    assert mapped("MediaBuy", "Tenant") == frozenset({"MediaBuy", "Tenant"})
    with pytest.raises(AssertionError, match="MediaBuyz"):
        mapped("MediaBuy", "MediaBuyz")


@pytest.mark.arch_guard
def test_classes_mapping_reads_the_family_from_the_mapper_and_refuses_an_unmapped_column() -> None:
    assert classes_mapping("creative_id") == frozenset({"Creative", "CreativeAssignment", "CreativeReview"})
    # A relationship of that name is not a column: Tenant has ``adapter_config``, and no class maps it as one.
    with pytest.raises(AssertionError, match="adapter_config"):
        classes_mapping("adapter_config")


@pytest.mark.arch_guard
def test_in_data_access_layer_is_the_repositories_package_and_the_session_modules() -> None:
    assert in_data_access_layer(REPOSITORIES_DIR + "media_buy.py")
    assert in_data_access_layer("src/core/database/database_session.py")
    assert not in_data_access_layer("src/core/database/queries.py")
    assert not in_data_access_layer("src/core/database/repositories.py")  # a sibling module is not the package
    assert not in_data_access_layer("src/admin/blueprints/inventory.py")


@pytest.mark.arch_guard
def test_extract_select_calls_reports_the_class_a_query_addresses(tmp_path: Path) -> None:
    """An aliased ``select`` and a column projection report the class, and the tenant filter is
    the query's own, not a ``tenant_id`` written near it; a ``select`` that is not SQLAlchemy's
    reports nothing."""
    source = tmp_path / "queries.py"
    source.write_text(
        "from sqlalchemy import select as sa_select\n"
        "from src.core.database.models import Creative as DBCreative\n"
        "\n"
        "def load(session, tid):\n"
        "    rows = session.scalars(sa_select(DBCreative).where(DBCreative.tenant_id == tid)).all()\n"
        "    return rows, session.scalars(sa_select(DBCreative.creative_id)).all()\n"
        "\n"
        "def other(select, tenant_id):\n"
        "    return select(DBCreative)\n",
        encoding="utf-8",
    )
    assert extract_select_calls(source, "load", models=["Creative"]) == [
        SelectCall("Creative", True, 5),
        SelectCall("Creative", False, 6),
    ]
    assert extract_select_calls(source, "other", models=["Creative"]) == []
    # A function the file does not hold is refused: "no query" there would pass on nothing.
    with pytest.raises(AssertionError, match="no function named 'renamed'"):
        extract_select_calls(source, "renamed", models=["Creative"])


@pytest.mark.arch_guard
def test_assert_violations_match_allowlist_passes_when_sets_equal() -> None:
    allowlist = {("tests/unit/test_foo.py", "test_bar")}
    assert_violations_match_allowlist(allowlist, allowlist)


@pytest.mark.arch_guard
def test_assert_violations_match_allowlist_flags_new_violations() -> None:
    with pytest.raises(AssertionError, match="new violations"):
        assert_violations_match_allowlist(
            {("src/core/new.py", "bad_fn")},
            set(),
            fix_hint="Fix the violation or add to the guard allowlist.",
        )


@pytest.mark.arch_guard
def test_assert_violations_match_allowlist_flags_stale_entries() -> None:
    with pytest.raises(AssertionError, match="stale entries"):
        assert_violations_match_allowlist(
            set(),
            {("src/core/fixed.py", "was_bad")},
            fix_hint="Remove fixed entries from the allowlist.",
        )


@pytest.mark.arch_guard
def test_assert_anchor_consistency_passes_when_values_match() -> None:
    sources = [
        (Path("Dockerfile"), "FROM python:3.12-slim"),
        (Path(".python-version"), "3.12.4\n"),
    ]
    pattern_map = {
        "Dockerfile": r"FROM python:([0-9]+\.[0-9]+)",
        ".python-version": r"^\s*([0-9]+\.[0-9]+)",
    }
    assert_anchor_consistency(sources, pattern_map, label="python")


@pytest.mark.arch_guard
def test_assert_anchor_consistency_flags_drift() -> None:
    sources = [
        (Path(".uv-version"), "0.11.15\n"),
        (Path("Dockerfile"), "ARG UV_VERSION=0.11.14\n"),
    ]
    with pytest.raises(AssertionError, match="uv version drift"):
        assert_anchor_consistency(sources, uv_version_pattern_map(), label="uv version")


@pytest.mark.arch_guard
def test_assert_anchor_consistency_flags_intra_file_drift() -> None:
    sources = [
        (
            Path("ci.yml"),
            f"services:\n  db1:\n    image: {postgres_image_ref('17-alpine')}\n  db2:\n    image: {postgres_image_ref('15-alpine')}\n",
        ),
    ]

    with pytest.raises(AssertionError, match="postgres image drift"):
        assert_anchor_consistency(sources, postgres_tag_pattern_map(), label="postgres image")


# ---------------------------------------------------------------------------
# iter_git_tracked_files fallback (PR #1567 round-3): the filesystem-walk
# fallback must be LOUD (RuntimeWarning) and hermetic w.r.t. untracked local
# dirs (.claude/ notes were producing spurious version-anchor guard failures
# in the in-network container, where the bind-mounted worktree's .git
# back-reference is unreachable and the fallback engages).
# ---------------------------------------------------------------------------


@pytest.mark.arch_guard
def test_git_unavailable_fallback_warns_and_prunes_claude(tmp_path: Path) -> None:
    """Positive fixture: no git metadata -> fallback engages loudly, .claude pruned."""
    (tmp_path / "kept.py").write_text("x = 1\n", encoding="utf-8")
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir()
    (claude_dir / "notes.md").write_text("untracked local notes\n", encoding="utf-8")

    with pytest.warns(RuntimeWarning, match="git ls-files.*failed.*falling back"):
        files = list(iter_git_tracked_files(tmp_path))

    names = {rel(f, tmp_path) for f in files}
    assert "kept.py" in names, f"fallback walk must yield regular files, got {sorted(names)}"
    assert not any(n.startswith(".claude/") for n in names), (
        f"fallback walk must prune .claude/ (untracked local notes leak into guard scans), got {sorted(names)}"
    )


@pytest.mark.arch_guard
def test_git_available_never_engages_fallback(tmp_path: Path) -> None:
    """Negative fixture: working git -> tracked files only, no fallback warning."""
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "tracked.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "untracked.py").write_text("y = 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "tracked.py"], cwd=tmp_path, check=True)

    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        files = list(iter_git_tracked_files(tmp_path))

    names = {rel(f, tmp_path) for f in files}
    assert names == {"tracked.py"}, (
        f"with working git the helper must yield exactly the tracked set (hermetic), got {sorted(names)}"
    )


# ---------------------------------------------------------------------------
# scan_src: the two suppression axes, and why their liveness rules differ.
#
# These run over a temporary tree via ``scan_dirs=`` rather than the real
# ``src/``, so they grade the RULE rather than whatever the repo happens to
# contain today. Both halves are tested: the exempt raise is exercised
# incidentally by a caller, but the skip_prefixes raise -- the semantically
# distinct half, and the one that makes a guard's scope boundary honest -- was
# graded by nothing until these landed.
# ---------------------------------------------------------------------------


def _flag_marker(tree: ast.Module) -> list[int]:
    """Trivial detector: every ``MARKER`` name reference is a violation."""
    return sorted(n.lineno for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == "MARKER")


def _tree(tmp_path: Path, **files: str) -> list[Path]:
    root = tmp_path / "src"
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return [root]


def test_scan_src_reports_only_files_the_detector_flags(tmp_path):
    dirs = _tree(tmp_path, **{"dirty.py": "MARKER\n", "clean.py": "x = 1\n"})

    found = scan_src(_flag_marker, scan_dirs=dirs)

    assert set(found) == {rel(dirs[0] / "dirty.py")}, "a file with no findings must be omitted entirely"


def test_scan_src_suppresses_an_exempt_file(tmp_path):
    dirs = _tree(tmp_path, **{"sanctioned.py": "MARKER\n"})

    found = scan_src(_flag_marker, exempt=frozenset({rel(dirs[0] / "sanctioned.py")}), scan_dirs=dirs)

    assert found == {}, "a live exemption must suppress its file"


def test_scan_src_raises_on_an_exemption_that_suppresses_nothing(tmp_path):
    """An exempt entry the detector never flags is worse than no entry.

    It reads as a considered decision while doing nothing, and pre-authorizes
    the violation if the file ever acquires one.
    """
    dirs = _tree(tmp_path, **{"clean.py": "x = 1\n"})

    with pytest.raises(AssertionError, match="dead exemption"):
        scan_src(_flag_marker, exempt=frozenset({rel(dirs[0] / "clean.py")}), scan_dirs=dirs)


def test_scan_src_raises_on_an_exemption_for_a_path_that_does_not_exist(tmp_path):
    dirs = _tree(tmp_path, **{"dirty.py": "MARKER\n"})

    with pytest.raises(AssertionError, match="dead exemption"):
        scan_src(_flag_marker, exempt=frozenset({"src/nonexistent.py"}), scan_dirs=dirs)


def test_scan_src_suppresses_a_prefix_when_at_least_one_file_under_it_is_flagged(tmp_path):
    """A scope boundary need only cover ONE violation, unlike an exemption.

    Most files under a legitimately-excluded subtree are clean; requiring each
    to be flagged would red the build on innocent files, which is why this rule
    is deliberately weaker than the exempt one.
    """
    dirs = _tree(tmp_path, **{"pkg/dirty.py": "MARKER\n", "pkg/clean.py": "x = 1\n", "outside.py": "MARKER\n"})

    found = scan_src(_flag_marker, skip_prefixes=(rel(dirs[0] / "pkg"),), scan_dirs=dirs)

    assert set(found) == {rel(dirs[0] / "outside.py")}, "the whole prefix must be excluded, clean files included"


def test_scan_src_raises_on_a_prefix_that_excludes_nothing(tmp_path):
    """A boundary with no violation behind it would silently permit the first one."""
    dirs = _tree(tmp_path, **{"pkg/clean.py": "x = 1\n", "outside.py": "MARKER\n"})

    with pytest.raises(AssertionError, match="dead scope boundary"):
        scan_src(_flag_marker, skip_prefixes=(rel(dirs[0] / "pkg"),), scan_dirs=dirs)


def test_scan_src_raises_on_a_prefix_matching_no_file_at_all(tmp_path):
    dirs = _tree(tmp_path, **{"dirty.py": "MARKER\n"})

    with pytest.raises(AssertionError, match="dead scope boundary"):
        scan_src(_flag_marker, skip_prefixes=("src/nonexistent/",), scan_dirs=dirs)


def test_scan_src_does_not_raise_when_nothing_is_suppressed(tmp_path):
    """Empty suppression sets have nothing that could be dead."""
    dirs = _tree(tmp_path, **{"dirty.py": "MARKER\n"})

    assert scan_src(_flag_marker, exempt=frozenset(), skip_prefixes=(), scan_dirs=dirs)


# ---------------------------------------------------------------------------
# scan_rows: the row-returning scan. It owns the walk and the accumulation, and it
# refuses the two scans that grade nothing: a root that is not there, and a scan
# whose skip leaves no module.
# ---------------------------------------------------------------------------


def _marker_rows(tree: ast.Module, relpath: str) -> list[tuple[str, int]]:
    return [(relpath, line) for line in _flag_marker(tree)]


@pytest.mark.arch_guard
def test_scan_rows_returns_every_row_of_every_module(tmp_path: Path) -> None:
    dirs = _tree(tmp_path, **{"a.py": "MARKER\nMARKER\n", "pkg/b.py": "MARKER\n", "clean.py": "x = 1\n"})

    rows = scan_rows(dirs, _marker_rows)

    a, b = rel(dirs[0] / "a.py"), rel(dirs[0] / "pkg" / "b.py")
    assert sorted(rows) == [(a, 1), (a, 2), (b, 1)]


@pytest.mark.arch_guard
def test_scan_rows_reads_a_named_file_as_a_root(tmp_path: Path) -> None:
    """A root that is a file is that one module, read beside a directory root in the order given."""
    dirs = _tree(tmp_path, **{"pkg/a.py": "MARKER\n", "pkg/b.py": "MARKER\n", "other/c.py": "MARKER\nMARKER\n"})
    named = dirs[0] / "other" / "c.py"

    rows = scan_rows([named, dirs[0] / "pkg"], _marker_rows)

    assert rows == [
        (rel(named), 1),
        (rel(named), 2),
        (rel(dirs[0] / "pkg" / "a.py"), 1),
        (rel(dirs[0] / "pkg" / "b.py"), 1),
    ]


@pytest.mark.arch_guard
def test_scan_rows_does_not_scan_a_file_skip_names(tmp_path: Path) -> None:
    dirs = _tree(tmp_path, **{"a.py": "MARKER\n", "b.py": "MARKER\n"})

    rows = scan_rows(dirs, _marker_rows, skip=lambda relpath: relpath.endswith("b.py"))

    assert rows == [(rel(dirs[0] / "a.py"), 1)]


@pytest.mark.arch_guard
def test_scan_rows_raises_on_a_root_that_does_not_exist(tmp_path: Path) -> None:
    dirs = _tree(tmp_path, **{"a.py": "MARKER\n"})

    with pytest.raises(AssertionError, match="do not exist"):
        scan_rows([*dirs, tmp_path / "srcc"], _marker_rows)
    with pytest.raises(AssertionError, match="do not exist"):
        scan_rows([dirs[0] / "renamed.py"], _marker_rows)


@pytest.mark.arch_guard
def test_scan_rows_raises_on_a_scan_that_grades_no_module(tmp_path: Path) -> None:
    dirs = _tree(tmp_path, **{"a.py": "MARKER\n"})

    with pytest.raises(AssertionError, match="was scanned"):
        scan_rows(dirs, _marker_rows, skip=lambda relpath: True)
