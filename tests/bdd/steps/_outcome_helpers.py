"""Outcome-based assertion helpers for E2E transport compatibility.

These helpers verify outcomes through the harness (which uses repositories
and the correctly-bound DB session), making assertions work across all
transports including E2E.

No raw session access. No db_session(ctx). The harness owns the session,
the repository owns the query, the helper owns the assertion.
"""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from tests.harness.transport import TransportResult

if TYPE_CHECKING:
    from src.core.database.models import AuditLog


class _WireMissing:
    """Type of :data:`WIRE_MISSING` — exists only to give it a readable repr."""

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return "<absent from wire>"


#: Sentinel distinguishing "the path is not on the wire at all" from "the path is
#: present and carries a JSON null". The two are different contract violations and
#: must never collapse: an unset optional object is ABSENT on a conformant wire, so
#: a serialized ``null`` is a schema-invalid serialization, not an absence.
WIRE_MISSING = _WireMissing()


def _wire_body(ctx: dict) -> dict:
    """The serialized success-path wire body, behind the loud guard.

    Every BDD transport (REST/A2A/MCP and the e2e variants) exposes the real
    success-path wire dict via ``ctx["wire_response"]``. There is no other kind:
    a missing wire is always a defect in the env, so this raises rather than
    falling back.

    It used to serialize the typed payload through ``model_dump`` when the
    transport was an explicit no-wire IMPL. That fallback turned a wire assertion
    into a serializer round-trip, and the pseudo-transport it served is deleted —
    so the branch, and the "is the transport unset or deliberately no-wire?"
    question it forced on every caller, are gone with it (GH #1744 was the
    narrower fix for the same hazard).

    When the dispatch stashed a ``TransportResult`` it delegates to that object's
    :meth:`require_wire`, so the step definitions and the integration tests share
    one guard rather than two copies free to drift.

    Sole guard implementation for :func:`wire_field`, :func:`wire_dict` and
    :func:`wire_absent` — three copies of it would be exactly the duplication the
    canonical-helper rule exists to prevent.

    A success-path helper reached on a scenario that actually ERRORED says so, and
    names the error. Without this the transport guard below would fire first and
    report "env does not stash success-path wire" — blaming the harness for what is
    really a failed request, which is the single most misleading diagnostic these
    helpers can emit.
    """
    result = ctx.get("result")
    if result is not None:
        # The guarded read lives on TransportResult, which is the object that HOLDS
        # the wire (origin/main). One implementation, so a step definition cannot
        # drift from an integration test asserting the same thing; it distinguishes
        # the same two failures this helper does — an error result never had a
        # success body, and a success result with no stashed body means the dispatch
        # bypassed the real pipeline.
        return result.require_wire()
    wire = ctx.get("wire_response")
    error = ctx.get("error")
    # The third conjunct this test used to carry — "and ctx['response'] is None" —
    # was retired with the ctx["response"] key: it suppressed this raise only so the
    # deleted IMPL model_dump fallback below could still RETURN a body, and with that
    # return path gone every wire-less path here raises anyway, so it now chose the
    # worse of two diagnostics and nothing else.
    if wire is None and error is not None:
        raise AssertionError(f"expected a success response, got error: {error!r}")
    transport = ctx.get("transport")
    if wire is None:
        # No serializer fallback any more. It existed for an explicit IMPL
        # pseudo-transport (no wire), which is deleted: every BDD scenario now
        # runs on a real wire, so a missing wire is a defect in the env, never a
        # legitimate no-wire case to serialize around.
        raise AssertionError(
            f"{transport}: wire_response missing — the env does not stash success-path "
            "wire. Every BDD transport is a real wire; there is no no-wire fallback."
        )
    return wire


def _dig(doc: Any, path: str) -> Any:
    """Walk a dotted path through nested JSON objects, or :data:`WIRE_MISSING`.

    The shared resolver behind :func:`wire_lookup` (whole-body reads) and
    :func:`_locate_entry` (per-entry matches) — one dotted-path convention across
    every wire helper, defined once.
    """
    cur: Any = doc
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return WIRE_MISSING
        cur = cur[part]
    return cur


def wire_lookup(ctx: dict, path: str) -> Any:
    """Resolve a dotted path on the success-path wire, or :data:`WIRE_MISSING` if absent.

    ``"a"`` reads a top-level key; ``"a.b.c"`` walks nested objects. A hop through a
    non-dict (e.g. a list or a scalar) counts as an absence rather than raising.

    This is the shared resolver behind :func:`wire_field` / :func:`wire_dict` /
    :func:`wire_absent`, exposed for the genuinely TRI-STATE oracle — one whose
    contract is "absent, or present with this value" (an outline column grading
    ``absent or false``; a conditional Then that only grades a block when the seller
    emits it). It ASSERTS NOTHING, so it is a primitive, not a competing assertion
    surface: whenever the oracle is binary, reach for wire_field/wire_absent instead,
    and never rebuild a private dotted-path resolver on top of this one.
    """
    return _dig(_wire_body(ctx), path)


def wire_field(ctx: dict, field: str) -> Any:
    """Return a success-response field, by dotted path, as the buyer sees it on the wire.

    ``field`` is a dotted path (``"media_buy.features.sandbox"``), of which a bare
    top-level key is the one-segment case.

    DUAL assert — the path must be both present AND non-null:

    - **absent** fails, naming the top-level keys actually on the wire;
    - **present but JSON null** fails too. These are optional object/array fields
      whose schemas do not admit ``null``, so a null on the wire is a serialization
      defect, not a populated section (observed on MCP ``structured_content``, which
      serializes unset ``None`` fields; #1592). Downgrading this to a presence-only
      check would silently reintroduce the vacuous-pass class this helper exists to
      catch — see :func:`wire_absent` for the symmetric rule.
    """
    value = wire_lookup(ctx, field)
    assert value is not WIRE_MISSING, f"{field!r} absent from wire response (top-level keys: {sorted(_wire_body(ctx))})"
    assert value is not None, f"{field!r} is JSON null on the wire — schema-invalid serialization of an unset field"
    return value


def wire_product_ids(ctx: dict) -> list[str]:
    """The ``product_id`` of every product in ``products[]``, in the order the buyer receives them."""
    return [product["product_id"] for product in wire_field(ctx, "products")]


def wire_dict(ctx: dict, path: str | None = None) -> dict:
    """Return the success-path wire body — the whole envelope, or the object at *path*.

    The dict analogue of :func:`wire_field` — use when an oracle must test key
    PRESENCE/ABSENCE (e.g. an optional field) rather than read one known field.
    With ``path``, resolves the same dotted path :func:`wire_field` does (same
    absent/null dual assert) and additionally pins that the resolved value IS a
    JSON object, so a caller that goes on to index it cannot fail with a confusing
    ``TypeError`` on a scalar. Shares the same loud guard on a non-stashing env.
    """
    doc = _wire_body(ctx)
    if path is None:
        return doc
    value = wire_field(ctx, path)
    assert isinstance(value, dict), f"{path!r} is not a JSON object on the wire: {value!r}"
    return value


def capture_created_media_buy(ctx: dict) -> str:
    """Record the ``media_buy_id`` the create_media_buy response carried, as the buyer captures it.

    Read off the wire (``wire_field``), so a later read names the buy the buyer was told
    about, not one the harness seeded. Stored as ``ctx["created_media_buy_id"]``.
    """
    ctx["created_media_buy_id"] = wire_field(ctx, "media_buy_id")
    return ctx["created_media_buy_id"]


def capture_created_buy(ctx: dict) -> dict:
    """The create_media_buy response's body, as the buyer keeps it: ``ctx["created_buy"]``.

    The first step that asks reads it off the wire, which then holds the create's answer; every
    later step gets that same body, whatever request the scenario sent in between.
    """
    if "created_buy" not in ctx:
        ctx["created_buy"] = wire_dict(ctx)
    return ctx["created_buy"]


def assert_by_package_exactly(
    delivery: dict,
    rows: list[dict[str, str]],
    *,
    package_of: Callable[[str], str] = lambda cell: cell,
) -> None:
    """A ``media_buy_deliveries`` entry reports exactly *rows*' packages, each with these figures.

    Each row is a scenario table row: its ``package`` cell names the package, which
    *package_of* maps to the ``package_id`` expected on the wire (by default the cell is
    the id), and its other columns (``impressions``, ``spend``, ``pricing_model``,
    ``rate``, ``currency``, ``clicks``, any subset) are that package's figures. The set of
    ``by_package[].package_id`` must equal the expected ids, so a package the seller
    invented or dropped fails; then each named column is compared exactly against that
    package's entry, numbers parsed from the table. An empty cell means the entry carries
    no value for that column.
    """
    expected = {package_of(row["package"]): {k: v for k, v in row.items() if k != "package"} for row in rows}
    assert len(expected) == len(rows), f"the table names a package twice: {[row['package'] for row in rows]}"
    entries = delivery.get("by_package")
    assert isinstance(entries, list), f"by_package is not a JSON array on the wire: {entries!r}"
    by_id = {entry.get("package_id"): entry for entry in entries}
    assert len(by_id) == len(entries), f"by_package repeats a package_id: {[e.get('package_id') for e in entries]}"
    assert set(by_id) == set(expected), (
        f"by_package reports packages {sorted(map(str, by_id))}; expected exactly {sorted(expected)}"
    )
    for package_id, columns in expected.items():
        entry = by_id[package_id]
        for column, value in columns.items():
            actual = entry.get(column)
            if value == "":
                assert actual is None, f"by_package {package_id!r} {column}: expected none, got {actual!r}"
            elif column in ("impressions", "spend", "rate", "clicks"):
                assert actual is not None and float(actual) == float(value), (
                    f"by_package {package_id!r} {column}: expected {value}, got {actual!r}"
                )
            else:
                assert actual == value, f"by_package {package_id!r} {column}: expected {value!r}, got {actual!r}"


def _matching_entry_positions(entries: list, collection: str, match: dict[str, Any]) -> list[int]:
    assert isinstance(entries, list), f"{collection!r} is not a JSON array on the wire: {entries!r}"
    assert match, f"matching {collection!r} wire entries requires a field to match on"
    return [
        index
        for index, entry in enumerate(entries)
        if isinstance(entry, dict) and all(_dig(entry, key) == value for key, value in match.items())
    ]


def wire_matching_entries(entries: list, **match: Any) -> list[dict]:
    """Match captured entries by dotted fields, retaining zero or multiple matches.

    A nested field below a missing or null object is absent, as in ``wire_lookup``.
    """
    return [entries[index] for index in _matching_entry_positions(entries, "entries", match)]


def _wire_entry_summary(entries: list, match: dict[str, Any]) -> list:
    fields = ("account_id", "buyer_ref", "creative_id", "action", *match)
    return [
        {key: value for key in fields if (value := _dig(entry, key)) is not WIRE_MISSING}
        if isinstance(entry, dict)
        else entry
        for entry in entries
    ]


def wire_entry_position(entries: list, collection: str, /, **match: Any) -> int:
    """Return the original index of the unique wire entry matching the dotted fields."""
    positions = _matching_entry_positions(entries, collection, match)
    assert positions, (
        f"no {collection} entry matching {match!r}; the wire carried: {_wire_entry_summary(entries, match)}"
    )
    assert len(positions) == 1, (
        f"{match!r} matched {len(positions)} {collection} entries at {positions}, expected exactly one"
    )
    return positions[0]


def _locate_entry(entries: list, collection: str, index: int | None, match: dict[str, Any]) -> dict:
    """Read one wire entry by field match or by an explicit array index."""
    if index is None:
        return entries[wire_entry_position(entries, collection, **match)]

    assert isinstance(entries, list), f"{collection!r} is not a JSON array on the wire: {entries!r}"
    assert 0 <= index < len(entries), (
        f"{collection}[{index}] is out of range — the wire carried {len(entries)} entr(y/ies): "
        f"{_wire_entry_summary(entries, match)}"
    )
    entry = entries[index]
    assert isinstance(entry, dict), f"{collection} entry is not a JSON object on the wire: {entry!r}"
    return entry


def wire_entry(ctx: dict, collection: str, *, index: int | None = None, **match: Any) -> dict:
    """One entry of a per-entry SUCCESS response, located on the wire.

    A partial-success response (e.g. sync-accounts-response oneOf/0) carries its
    per-entry outcomes at ``accounts[]`` — INSIDE a success envelope — so
    ``assert_wire_error`` / ``wire_error_envelope``, which grade the error-envelope
    shape, structurally cannot serve them. Without this primitive the only way to
    reach an entry is a typed-payload read or a hand-rolled index, which is how the
    typed ``ctx["last_account"]`` stash grew 28 readers.

    Locate by ``**match`` on the entry's own wire fields — flat
    (``account_id="acct_1"``) or dotted for a nested one
    (``**{"brand.domain": "nike.com"}``, the same dotted convention
    :func:`wire_lookup` uses) — or, for a genuinely single-entry response, by ``index=0`` — in which case pin
    the count (``len(wire_field(ctx, "accounts")) == 1``) so index 0 is asserted
    rather than assumed. Built on :func:`wire_field`, so it inherits the loud guard.
    """
    return _locate_entry(wire_field(ctx, collection), collection, index, match)


def _errors_array(errors: Any, what: str) -> list:
    """One ``errors[]`` array read off the wire, with the derived ``message`` stripped.

    Sole implementation behind :func:`wire_entry_errors` and
    :func:`wire_advisory_errors` — the strip is the reason both are GUARD-SANCTIONED
    readers, and two copies of it would be free to drift apart.
    """
    assert isinstance(errors, list), f"{what} is not a JSON array on the wire: {errors!r}"
    return [
        {k: v for k, v in error.items() if k != "message"} if isinstance(error, dict) else error for error in errors
    ]


def wire_entry_errors(ctx: dict, collection: str, *, index: int | None = None, **match: Any) -> list:
    """The per-entry ``errors[]`` array of one entry, located on the wire.

    Per-entry errors are the partial-failure channel: a rejected row inside an
    otherwise successful response. Defaults to ``[]`` — an entry that succeeded
    carries no errors, and that absence is a legitimate outcome to assert on, not
    a missing-wire defect.

    RESTRICTED: the buyer-facing ``message`` is stripped from every entry before it is
    returned. This is a GUARD-SANCTIONED per-entry reader (it is blessed in the wire
    discipline guard's ``_PRIMITIVE_FUNCTIONS``), so handing back the sentence would make it
    a blessed door through which a step could assert prose — the exact class this
    reader is sanctioned to replace. The sentence is a function of the entry's CODE through
    CODE_TABLE, so nothing is lost: assert ``code``, ``recovery``, ``field`` or ``details``.
    """
    entry = _locate_entry(wire_field(ctx, collection), collection, index, match)
    return _errors_array(entry.get("errors") or [], f"{collection} entry errors")


def wire_envelope_errors(ctx: dict) -> list:
    """The ``errors[]`` of a FAILED response's two-layer envelope, located on the wire.

    The third member of the family, and the one that was missing: :func:`wire_entry_errors`
    reads a rejected row inside an otherwise successful response, :func:`wire_advisory_errors`
    reads the task-level advisory array ON a success, and this reads the array on a response
    that FAILED outright. All three are the same protocol position in different documents,
    which is precisely why the wire-discipline guard treats ``errors`` as the harness's
    business rather than each step module's: without this one, a step needing it wrote
    ``envelope.get("errors")`` itself and the guard flagged it, correctly.

    Goes through ``result.error_envelope()``, which RAISES when no envelope was captured —
    so a dead wire path fails loudly here instead of returning ``[]`` and letting a caller
    read "no errors" as "the seller reported none".

    Non-empty is asserted, unlike the entry reader's ``[]`` default: a response that failed
    and carries no ``errors[]`` has nothing for a buyer to act on, so that is a defect rather
    than a legitimate outcome to grade.

    ``message`` is stripped by :func:`_errors_array`, same as its siblings — the sentence is
    a function of the code through CODE_TABLE, so asserting both checks the table against
    itself.
    """
    envelope = ctx["result"].error_envelope()
    entries = _errors_array(envelope.get("errors"), "error envelope errors")
    assert entries, f"the error envelope carries no errors[] to grade: {envelope!r}"
    return entries


def wire_advisory_errors(ctx: dict) -> list:
    """The response's TOP-LEVEL ``errors[]`` — the task-level advisory channel.

    A successful document that still has something to report about part of what was
    asked: ``get-media-buy-delivery-response.json`` declares the array for exactly this
    ("Task-specific errors and warnings (e.g., missing delivery data, reporting platform
    issues)"). Distinct from :func:`wire_entry_errors`, which reads the errors of ONE
    entry inside a collection, and from ``assert_wire_error``, which grades a REFUSAL —
    a response carrying advisories is not a refusal and has no error envelope at all.

    Defaults to ``[]``: a request where nothing went wrong carries none, and that
    absence is an outcome to assert on rather than a missing wire. ``message`` is
    stripped for the same reason it is stripped per entry.
    """
    return _advisory_errors(_wire_body(ctx))


def delivered_advisory_errors(ctx: dict) -> list:
    """The top-level ``errors[]`` of the delivery report the last webhook delivered, as it crossed the socket.

    The report is the webhook envelope's ``result`` (UC-004's reader,
    ``_get_last_webhook_result``), which carries the same advisory channel as a response.
    """
    from tests.bdd.steps.domain.uc004_delivery import _get_last_webhook_result

    return _advisory_errors(_get_last_webhook_result(ctx))


def _advisory_errors(document: dict) -> list:
    """The top-level ``errors[]`` of a success *document*: the one reader of that advisory channel.

    Private: a step reads it through :func:`wire_advisory_errors` (the response) or
    :func:`delivered_advisory_errors` (a delivered report), each of which reads the document
    off the wire itself, so no step hands it a document of its own making. Defaults to ``[]``;
    ``message`` is stripped through :func:`_errors_array`.
    """
    return _errors_array(document.get("errors") or [], "response errors")


def wire_advisory(entries: list, **match: Any) -> dict:
    """Locate exactly one advisory in an already-captured errors array.

    BDD steps pass ``wire_advisory_errors(ctx)``; a wire integration test can pass
    its raw array to retain the original entry, including its message.
    """
    return _locate_entry(entries, "errors", None, match)


#: The fields media-buy/get-media-buys-response.json requires on a package's ``snapshot``.
SNAPSHOT_REQUIRED_FIELDS = frozenset({"as_of", "staleness_seconds", "impressions", "spend"})


def assert_wire_snapshot_complete(package: dict) -> None:
    """The wire *package* of a get_media_buys response carries a snapshot with every required field."""
    snapshot = package.get("snapshot")
    assert isinstance(snapshot, dict), f"package {package.get('package_id')!r} carries no snapshot: {package!r}"
    missing = SNAPSHOT_REQUIRED_FIELDS - snapshot.keys()
    assert missing == set(), f"package {package.get('package_id')!r}'s snapshot lacks {sorted(missing)}"


def wire_absent(ctx: dict, path: str) -> None:
    """Assert the dotted *path* is not present on the success-path wire at all.

    The strict complement of :func:`wire_field`: only the missing key counts as
    absent. A path that resolves to a JSON ``null`` is PRESENT and therefore FAILS
    here — an unset optional section must not appear on the wire at all, and a
    serialized ``null`` is the schema-invalid emission this asserts against.
    """
    value = wire_lookup(ctx, path)
    assert value is WIRE_MISSING, f"{path!r} unexpectedly present on the wire: {value!r}"


def wire_absent_or_false(ctx: dict, path: str) -> None:
    """Assert the dotted *path* is absent from the success-path wire or is JSON ``false``.

    The tri-state oracle for an optional flag whose only claim is ``true``: absent and
    ``false`` say the same thing, and anything else (``true``, ``null``, a non-boolean)
    fails.
    """
    value = wire_lookup(ctx, path)
    assert value is WIRE_MISSING or value is False, f"{path!r} expected absent or false on the wire, got {value!r}"


def assert_listed_format_option_ref(entry: dict[str, Any], sent: dict[str, Any]) -> None:
    """Assert a listed creative's ``format_option_ref`` is the document the buyer sent.

    Whole-document equality, not a subset: ``scope`` is the discriminator of
    core/format-option-ref.json's oneOf, and a subset check over the members the seller DID
    emit passes while it is gone. The product arm's ``publisher_domain: false`` makes the
    other direction matter too -- an extra member is as wrong as a missing one.
    """
    listed = entry.get("format_option_ref")
    assert listed == sent, f"the listed format_option_ref is not the reference the buyer sent: {listed!r} != {sent!r}"


def assert_listed_on_canonical_kind(
    entry: dict[str, Any], kind: str, *, option_ref: dict[str, Any] | None = None
) -> None:
    """Assert a list_creatives wire entry sits on the canonical arm with format kind *kind*.

    creative/list-creatives-response.json's item is a oneOf over the format identity: the
    canonical arm requires ``format_kind`` and forbids ``format_id``. The kind is compared
    by VALUE (a presence check passes on the wrong identity) and ``format_id`` must be
    absent. When *option_ref* is given, the entry must also carry exactly that
    ``format_option_ref`` (:func:`assert_listed_format_option_ref`).
    """
    assert entry.get("format_kind") == kind, (
        f"expected the listed creative on format_kind {kind!r}, got {entry.get('format_kind')!r}: {entry}"
    )
    assert "format_id" not in entry, f"a creative synced by format_kind is listed with a format_id: {entry}"
    if option_ref is not None:
        assert_listed_format_option_ref(entry, option_ref)


def stored_package_config(ctx: dict, media_buy_id: str, package_id: str) -> dict[str, Any]:
    """The persisted ``package_config`` for one package, through the repository.

    Reached from a UoW rather than a raw ``select()``: the repository's ``get_package``
    joins through MediaBuy for tenant scoping, so this reads the row the way production
    reads it and cannot see another tenant's package.

    HERE rather than in one feature's step module because two features now read stored
    package state for the same reason -- a response-only assertion is echo-satisfiable, so
    a scenario that claims the seller RECORDED something has to read the record. This
    module is where that belongs: "the harness owns the session, the repository owns the
    query, the helper owns the assertion".
    """
    from src.core.database.repositories.uow import MediaBuyUoW

    tenant = ctx.get("tenant")
    assert tenant is not None, "No tenant in ctx — conftest must seed one"
    with MediaBuyUoW(tenant.tenant_id) as uow:
        assert uow.media_buys is not None
        row = uow.media_buys.get_package(media_buy_id, package_id)
        assert row is not None, (
            f"no persisted package {package_id!r} on media buy {media_buy_id!r}; "
            "the create reported it but stored nothing"
        )
        return dict(row.package_config or {})


def stored_creative_column(ctx: dict, creative_id: str, column: str) -> Any:
    """One column of the scenario principal's stored creative *creative_id*, through the repository.

    The same reason as :func:`stored_package_config`: a sync response does not carry what a
    seller stored, so a scenario claiming the seller RECORDED something reads the record.
    The value is read INSIDE the unit of work, because a row returned past the block is
    detached and every attribute read raises DetachedInstanceError.
    """
    from src.core.database.repositories.uow import CreativeUoW

    tenant, principal = ctx.get("tenant"), ctx.get("principal")
    assert tenant is not None and principal is not None, "No tenant/principal in ctx — conftest must seed them"
    with CreativeUoW(tenant.tenant_id) as uow:
        assert uow.creatives is not None
        row = uow.creatives.get_by_id(creative_id, principal.principal_id)
        assert row is not None, f"no creative {creative_id!r} was stored for principal {principal.principal_id!r}"
        return getattr(row, column)


def assert_sync_entry_refused_and_not_stored(
    ctx: dict, creative_id: str, code: str, *, field: str | None = None
) -> None:
    """The sync's batch entry for *creative_id* FAILED with exactly *code*, and no row was written.

    sync_creatives is a batch tool: one refused creative is an entry with ``action: failed``
    and its own ``errors``, while the request completes. So the refusal is read off the
    typed payload by ``creative_id`` (``payload_or_none`` keeps the value's provenance), and
    the absence is read back through ``CreativeUoW`` -- the wire alone cannot tell a seller
    that refused BEFORE writing from one that wrote the row and then answered an error.

    *field*, when given, is the entry error's ``field``: which member the buyer corrects.
    """
    from src.core.database.repositories.uow import CreativeUoW

    resp = payload_or_none(ctx)
    assert resp is not None, (
        f"the dispatch produced no payload, so the batch never answered about {creative_id!r} ({ctx.get('error')!r})"
    )
    entries = {entry.creative_id: entry for entry in resp.creatives}
    assert creative_id in entries, f"the batch answered about {sorted(entries)}, not {creative_id!r}"
    entry = entries[creative_id]
    action = entry.action.value if hasattr(entry.action, "value") else str(entry.action)
    assert action == "failed", f"the creative was reported {action!r}; any action but failed means it was admitted"
    errors = entry.errors or []
    assert [error.code for error in errors] == [code], f"expected exactly {code} on the entry, got {errors!r}"
    if field is not None:
        assert errors[0].field == field, f"the refusal names {errors[0].field!r}, expected {field!r}"
    # Values, not rows: a ``Creative`` read past the UoW is detached and raises on attribute
    # access, which would surface as a DetachedInstanceError instead of this assertion.
    with CreativeUoW(ctx["tenant"].tenant_id) as uow:
        assert uow.creatives is not None
        stored = {c.creative_id for c in uow.creatives.list_by_principal(ctx["principal"].principal_id)}
    assert creative_id not in stored, f"the seller refused {creative_id!r} on the wire but STORED it anyway"


def parked_media_buy(ctx: dict) -> Any:
    """The one media buy the scenario's tenant holds, through the repository.

    FORCED rather than preferred, which is why it is a helper and not a wire read: a buy
    parked for a human decision is answered with the SUBMITTED task envelope, and that
    envelope carries no ``media_buy_id`` — correctly, since nothing is on the ad server
    yet. So a scenario about a parked buy cannot address it by id and has to find it by
    tenant.

    Tenant-scoped by the repository's own ``tenant_id`` rather than by a predicate written
    here, so this cannot see another tenant's buy. Asserts there is EXACTLY one: these
    scenarios send one request, and "the first of several" would silently grade whichever
    the database happened to order first.
    """
    from src.core.database.repositories.uow import MediaBuyUoW

    tenant = ctx.get("tenant")
    assert tenant is not None, "No tenant in ctx — conftest must seed one"
    with MediaBuyUoW(tenant.tenant_id) as uow:
        assert uow.media_buys is not None
        buys = uow.media_buys.list_all()
        assert len(buys) == 1, (
            f"expected exactly one media buy for {tenant.tenant_id!r} to identify the parked buy, "
            f"got {[b.media_buy_id for b in buys]}"
        )
        buy = buys[0]
        # Read the ids out while the unit is open; the row detaches on exit.
        return SimpleNamespace(media_buy_id=buy.media_buy_id, status=buy.status)


def _real_wire_error_envelope(ctx: dict) -> dict | None:
    """Read ``TransportResult.wire_error_envelope`` — the ONE attribute-access site.

    Every reader of this field, anywhere in ``tests/bdd/steps/``, must go through
    this module (:func:`error_envelope_or_none`, :func:`wire_error_envelope_or_none`
    or :func:`wire_error_dict`) rather than hand-rolling
    ``getattr(result, "wire_error_envelope", None)`` — enforced by
    ``test_architecture_bdd_wire_discipline.py``'s access-pattern check, which
    exempts this module because it DEFINES the accessors.

    Wire-only, with no synthesized-envelope disjunction behind it. The envelope a
    boundary translator WOULD have emitted against a caught exception is a
    reconstruction, not what the buyer received; the IMPL pseudo-transport that was
    its only consumer is deleted, and with it the fallback that could not fail.
    """
    result = ctx.get("result")
    return getattr(result, "wire_error_envelope", None) if result is not None else None


def error_envelope_or_none(ctx: dict) -> dict | None:
    """The error envelope for this dispatch, or ``None`` when there is none.

    The ctx-side adapter for the error path — the same relationship
    :func:`_wire_body` has to the success path. Steps hold a ctx and the envelope
    lives on the result, so without this every ctx-holding call site re-spells the
    ``ctx.get("result")`` dance, which is N copies of the decision this module
    exists to make once.

    Returns ``None`` rather than raising, because every ctx-side caller branches on
    envelope-presence as control flow: an MCP dispatch can fail with a ``ToolError``
    that is genuinely not an AdCP envelope, and a step that grades THAT needs to see
    the absence rather than an assertion failure.

    Same single implementation as :func:`wire_error_envelope_or_none`: the two names
    diverged only while an IMPL result could carry a synthesized envelope this one
    would have accepted. That transport is gone, so both mean "the real wire
    envelope, or nothing", and they share one body rather than two that could drift.
    """
    return _real_wire_error_envelope(ctx)


def wire_error_envelope_or_none(ctx: dict) -> dict | None:
    """Return the REAL wire error envelope (REST/A2A/MCP) captured for this dispatch, or ``None``.

    No loud guard — the tolerant counterpart to :func:`wire_error_dict`. Use it
    where a caller must distinguish "a wire envelope was captured" from "none was"
    BEFORE delegating to ``TransportResult.assert_wire_error``, which reads
    ``wire_error_envelope`` specifically and would otherwise raise its own, less
    informative, diagnosis (``then_error_recovery``'s reason for using this rather
    than :func:`wire_error_dict`).
    """
    return _real_wire_error_envelope(ctx)


def wire_error_dict(ctx: dict) -> dict:
    """Return the full error-path wire envelope as the buyer sees it on the wire.

    The error-path analogue of :func:`wire_dict` — the single guarded accessor for
    ``TransportResult.wire_error_envelope``, which its own docstring names "the
    canonical field for error verification" (``tests/CLAUDE.md`` § Error
    Verification Policy) and whose ``assert_wire_error`` is "the single
    harness-provided way to verify an error on the wire — step definitions must not
    hand-roll envelope parsing". Callers that only need to READ a field off the
    envelope (e.g. a ``context.correlation_id`` echo check) call this; callers
    verifying the error SHAPE call ``result.assert_wire_error(...)`` — or
    :func:`assert_wire_rejection` — which is the single shape authority.

    Shares the same loud guard as :func:`wire_dict`, for the same reason: a dispatch
    that captured no error envelope raises instead of silently asserting nothing.
    There is no no-wire fallback to a synthesized envelope; that reconstruction
    could not fail, and the pseudo-transport it served is deleted.
    """
    result = _require(ctx, "result", hint="expected an error dispatch")
    envelope = _real_wire_error_envelope(ctx)
    assert envelope is not None, (
        f"no wire error envelope was captured for this dispatch ({result!r}) — the operation "
        "either succeeded or errored before reaching a transport, so there is nothing the buyer "
        "received to assert on. Grade the success wire (wire_dict) or fix the dispatch."
    )
    return envelope


def assert_wire_rejection(ctx: dict, code: str, *, recovery: str, field: str) -> None:
    """Assert the wire error envelope is *code* / *recovery* and names *field*.

    One implementation for every "the request is rejected with <CODE> naming field
    <f>" Then step. Each such step keeps its own literal Gherkin text — replacing
    them with one ``{code}``-parameterized parser would leave two parsers matching
    the same sentence, resolved by pytest-bdd's scan order, and the shadowed body
    would silently stop grading (``test_architecture_bdd_no_shadowed_steps``
    compares text ACROSS modules, so it would not catch it). Thin steps over a
    shared helper give DRY without the shadow.

    Routes through ``TransportResult.assert_wire_error`` rather than calling
    ``assert_envelope_shape`` on a hand-fetched envelope: that method forwards to
    the same shape check and adds two things a direct call drops — the CODE_TABLE
    emittability check (a code no raise site can put on the wire fails loudly
    instead of matching nothing) and the no-envelope diagnosis. It is also wire-only,
    so this oracle can never be satisfied by a harness-side reconstruction.
    """
    _require(ctx, "result", hint="no dispatch was recorded").assert_wire_error(code, recovery=recovery, field=field)


#: The ``ErrorProblem`` keys (``src/core/errors/details.py``) a problems table may name as columns.
_PROBLEM_COLUMNS = ("subject_type", "subject_id", "field", "code")


def assert_refusal_problems(ctx: dict, code: str, expected: list[dict[str, str]]) -> None:
    """Assert ``details.problems[]`` of the *code* refusal is exactly *expected*, on the keys its rows name.

    One implementation for every "the refusal's problems are exactly" Then step, so a change
    to the problem shape is made here. A row names ``code`` and any of ``subject_type |
    subject_id | field``; an empty cell is a problem that states no such key. A key
    ``ErrorProblem`` does not have fails the assertion, so a mistyped column is not read as
    one the scenario left out, and a key no row names is not compared. The whole list is
    compared, sorted, so a missing, extra or repeated problem fails it and their order does
    not.

    The details are read through ``TransportResult.wire_error_details``, which first asserts
    that the envelope carries *code* with the recovery the pinned code table gives it.
    """
    columns = list(expected[0])
    unknown = [column for column in columns if column not in _PROBLEM_COLUMNS]
    assert not unknown, f"the problems table names {unknown}, which are none of {list(_PROBLEM_COLUMNS)}"
    assert "code" in columns, f"the problems table names {columns} and no 'code', which every problem has"
    result = _require(ctx, "result", hint="no dispatch was recorded")
    problems = result.wire_error_details(code).get("problems") or []
    held = sorted(tuple(str(problem.get(column) or "") for column in columns) for problem in problems)
    wanted = sorted(tuple(row[column] for column in columns) for row in expected)
    assert held == wanted, f"the {code} refusal's problems are {held} as {columns}, not {wanted}: {problems}"


def _require(ctx: dict, key: str, *, hint: str | None = None) -> object:
    """Return ``ctx[key]``, failing with a diagnostic if it is absent.

    Then steps read entities and outcomes a prior step was expected to put in
    ``ctx``. Reading ``ctx[key]`` by subscript raises a bare ``KeyError`` when
    that step did not populate it — giving no hint why. This helper raises an
    ``AssertionError`` that names the missing key, includes an optional hint,
    and surfaces any recorded error instead.

    ``env`` is intentionally not routed through this helper: the harness
    guarantees it and the ``no-silent-env`` guard requires ``ctx["env"]``.
    """
    val = ctx.get(key)
    detail = f" {hint}" if hint else ""
    assert val is not None, f"Expected ctx[{key!r}] in ctx but none found.{detail} Recorded error: {ctx.get('error')!r}"
    return val


def payload_or_none(ctx: dict) -> object | None:
    """The dispatch's typed payload, or ``None`` when it produced an error.

    For steps that BRANCH on which path ran ("success response must not contain
    X; error response must not contain Y") rather than reading a value. Those
    steps used ``ctx.get("response")`` as the selector, and they need a selector
    that still works now the dispatch seams stop writing that copy.

    Returns None both when no dispatch happened and when the dispatch errored —
    a branch selector does not care which, and the error branch it falls into
    reports the difference. A step that genuinely REQUIRES a payload calls
    :func:`require_payload`, which raises instead.
    """
    result = ctx.get("result")
    if not isinstance(result, TransportResult):
        return ctx.get("self_dispatched_response")
    return result.payload


def require_payload(ctx: dict) -> object:
    """Return the typed payload of the dispatch that just ran.

    Reads the ``TransportResult`` the dispatch seams stash under
    ``ctx["result"]``, so the value arrives WITH its provenance rather than as a
    detached copy. Fails loudly when no dispatch happened, and separately when
    the dispatch recorded an error — a Then that asks for a payload after an
    error path is asking the wrong question, and a bare ``KeyError`` would not
    say so.
    """
    result = ctx.get("result")
    if not isinstance(result, TransportResult):
        # Second NAMED source: modules whose When still calls production directly
        # (uc011's _list_accounts_impl) stash under ctx["self_dispatched_response"],
        # and the GENERIC Then steps are shared with them. Both sources are explicit
        # keys, which is the point — the removed ctx["response"] was written by
        # dispatch AND by self-dispatching modules AND (in one case) held a REQUEST,
        # so a reader could not tell what it had. These two can always be told apart,
        # and when the pinned modules migrate the branch simply disappears.
        self_dispatched = ctx.get("self_dispatched_response")
        if self_dispatched is not None:
            return self_dispatched
        failure = ctx.get("error")
        if failure is not None:
            raise AssertionError(
                f"no TransportResult in ctx because the dispatch RAISED: {failure!r} — "
                "there is no payload; assert on the error instead"
            )
        raise AssertionError(
            "no TransportResult in ctx — the When step did not dispatch through "
            "dispatch_request/_call_via, so there is no payload to read"
        )
    if result.payload is None:
        raise AssertionError(f"the dispatch produced no payload — it errored instead. Recorded error: {result.error!r}")
    return result.payload


def _require_error(ctx: dict) -> object:
    """Return ctx["error"], failing with a diagnostic if no error was recorded.

    Then steps on an error path read ``ctx["error"]``. By subscript that raises
    a bare ``KeyError`` when the operation actually succeeded — giving no hint
    that the expected error never happened. This helper raises an
    ``AssertionError`` that says an error was expected and surfaces the response
    produced instead.
    """
    error = ctx.get("error")
    assert error is not None, (
        "Expected an error to be recorded in ctx but none found — the operation "
        f"may have succeeded. Result: {ctx.get('result')!r}"
    )
    return error


def _get_response_field(resp: object, field: str) -> object:
    """Extract a field from a response, handling wrapper types."""
    if hasattr(resp, field):
        return getattr(resp, field)
    inner = getattr(resp, "response", None)
    if inner is not None and hasattr(inner, field):
        return getattr(inner, field)
    if isinstance(resp, dict):
        return resp.get(field)
    return None


def is_e2e(ctx: dict) -> bool:
    """Check if the current transport is E2E (Docker-based)."""
    transport = ctx.get("transport")
    return transport is not None and hasattr(transport, "value") and str(transport.value).startswith("e2e_")


def assert_media_buy_created(ctx: dict, media_buy_id: str | None = None) -> object:
    """Verify media buy exists in DB through the harness.

    Returns the MediaBuy ORM instance for further assertions. Read through ``env.get_one``,
    which every harness env carries, scoped to the env's tenant: the ``env.get_media_buy`` this
    used to call is declared by no env, so every caller died on an AttributeError.
    """
    from src.core.database.models import MediaBuy

    env = ctx["env"]

    if media_buy_id is None:
        resp = payload_or_none(ctx)
        if resp is not None:
            media_buy_id = _get_response_field(resp, "media_buy_id")

    assert media_buy_id is not None, "No media_buy_id available to verify creation"

    mb = env.get_one(MediaBuy, media_buy_id=media_buy_id, tenant_id=env.tenant_id)
    assert mb is not None, f"the create answered {media_buy_id!r} but the seller stored no such media buy"
    return mb


def assert_adapter_executed(ctx: dict) -> object:
    """Verify adapter ran by checking DB state through the harness.

    A media buy that reaches a non-draft status proves the adapter was invoked.
    """
    mb = assert_media_buy_created(ctx)
    executed_statuses = ("active", "completed", "pending_approval", "pending_start", "submitted")
    assert mb.status in executed_statuses, (
        f"Media buy status '{mb.status}' does not confirm adapter execution. Expected one of {executed_statuses}."
    )
    return mb


def assert_audit_logged(ctx: dict, *, operation_substring: str = "create_media_buy") -> None:
    """Assert the PERSISTED audit trail carries an entry for the operation.

    Read from the audit_logs table through the harness on every transport -- "the
    database is the audit authority" (src/core/audit_logger.py). A call on an audit
    logger mock graded the call, not the record, and existed only in process.
    """
    env = ctx["env"]
    logs = env.get_audit_logs(operation_substring)
    assert logs, f"Expected audit_logs entry containing '{operation_substring}' for tenant {env._tenant_id}"


def sole_audit_row(ctx: dict, operation: str) -> AuditLog:
    """The one audit row for the tool *operation* this scenario's request wrote.

    Matches on the bare tool name after the adapter prefix (``AdCP.get_products``)
    through ``env.get_audit_logs(operation=...)``, so an ``<operation>_failure`` row
    is never returned. Exactly one row, so a foreign one cannot satisfy it either; it
    must carry a timestamp and name the principal the env presented on the wire.
    """
    env = ctx["env"]
    rows: list[AuditLog] = env.get_audit_logs(operation=operation)
    assert len(rows) == 1, f"Expected one .{operation} audit row, got {[(r.operation, r.details) for r in rows]}"
    row = rows[0]
    assert row.timestamp is not None, f"{row.operation} audit row has no timestamp"
    assert row.principal_id == env.principal_id, (
        f"{row.operation} audit row names principal {row.principal_id!r}, not the caller {env.principal_id!r}"
    )
    return row


def _assert_create_audited(ctx: dict, carries: Callable[[AuditLog], object], what: str) -> None:
    """Assert the audit trail holds a pending-approval row, or a successful create row that ``carries``.

    The one rule both create_media_buy audit Thens share: a pending-approval row stands
    in for the create row, since the adapter is not called until approval.
    """
    env = ctx["env"]
    found = bool(env.get_audit_logs(operation_substring="pending_approval")) or any(
        log.success is True and carries(log) for log in env.get_audit_logs(operation="create_media_buy")
    )
    assert found, (
        f"Expected audit entry for {what}, found: {[(log.operation, log.success) for log in env.get_audit_logs()]}"
    )


def assert_audit_approval_logged(ctx: dict) -> None:
    """Assert the persisted audit trail records the approval decision.

    Either the pending-approval entry, or the successful create entry carrying the
    created media buy's id -- the auto-approved decision.
    """
    _assert_create_audited(ctx, lambda log: "media_buy_id" in (log.details or {}), "approval decision")


def assert_audit_adapter_logged(ctx: dict) -> None:
    """Assert the persisted audit trail records the adapter execution.

    If the media buy went to pending_approval, the adapter was not called — that's
    correct behavior, and the pending entry is what the trail carries instead.
    """
    _assert_create_audited(ctx, lambda log: log.details, "adapter execution or pending_approval")
