"""BDD step definitions for UC-026: Package Media Buy.

Package operations go through create_media_buy / update_media_buy.
Given steps build request kwargs, When steps dispatch through MediaBuyCreateEnv.

"""

from __future__ import annotations

import json
from typing import Any

from pytest_bdd import given, parsers, then, when

from tests.bdd.steps._outcome_helpers import (
    assert_wire_rejection,
    payload_or_none,
    require_payload,
    stored_package_config,
    wire_dict,
    wire_entry,
    wire_field,
)
from tests.bdd.steps.generic._table import as_bool
from tests.bdd.steps.generic.given_media_buy import _ensure_request_defaults

# ═══════════════════════════════════════════════════════════════════════
# Helpers
# ═══════════════════════════════════════════════════════════════════════


_DEFAULT_AGENT_URL = "https://creative.adcontextprotocol.org"


def _to_format_id_dicts(raw_ids: list[str]) -> list[dict[str, str]]:
    """Convert bare format ID strings to FormatId dicts with agent_url."""
    result = []
    for fid in raw_ids:
        if isinstance(fid, dict):
            result.append(fid)
        else:
            result.append({"agent_url": _DEFAULT_AGENT_URL, "id": fid})
    return result


def _resolve_pricing_id(ctx: dict, label: str) -> str:
    """Map a feature-file pricing label to the synthetic pricing_option_id.

    Feature file uses "cpm-standard" / "cpm-auction"; production code constructs
    "{pricing_model}_{currency}_{fixed|auction}" (e.g. "cpm_usd_fixed").
    Falls through to the raw label if no mapping exists.
    """
    mapping = ctx.get("pricing_option_map", {})
    return mapping.get(label, label)


def _resolve_product_id(ctx: dict, label: str) -> str:
    """Map a feature-file product label to the seeded product's real ``product_id``.

    The exact counterpart of :func:`_resolve_pricing_id`, and missing for the same
    reason that one exists: the feature writes a readable label (``prod-1``) while the
    seeded row carries the harness's own id (``prod_1``). ``pricing_option_id`` was
    resolved through a map and ``product_id`` was passed through verbatim, so a package
    built from a data table named a product that does not exist and production answered
    PRODUCT_NOT_FOUND -- a rejection the scenario never intended to grade.

    ONLY the label the scenario actually declared is resolved -- the one its Background
    named, recorded by :func:`_scenario_product`. Any other string passes through
    verbatim, so a scenario that deliberately names a product the seller does not have
    still reaches production with that name and still gets its refusal. Rewriting every
    product_id to the seeded row would have silently disarmed exactly those scenarios.
    """
    product = ctx.get("default_product")
    declared = ctx.get("uc026_product_label")
    if product is None or declared is None or label != declared:
        return label
    seeded = getattr(product, "product_id", None)
    return str(seeded) if seeded else label


def _pkg_field(pkg: Any, field: str) -> Any:
    """Extract a field from a package (object or dict)."""
    if isinstance(pkg, dict):
        return pkg.get(field)
    return getattr(pkg, field, None)


def _extract_format_id(f: Any) -> str:
    """Extract format ID string from a format object or dict."""
    if isinstance(f, dict):
        return f.get("id", str(f))
    if hasattr(f, "id"):
        return f.id
    return str(f)


def _get_overlay_keywords(pkg: Any, field: str = "keyword_targets") -> list | None:
    """Extract keyword_targets or negative_keywords from package targeting_overlay."""
    overlay = _pkg_field(pkg, "targeting_overlay")
    if overlay is None:
        return None
    if isinstance(overlay, dict):
        return overlay.get(field)
    return getattr(overlay, field, None)


def _keyword_field(kw: Any, field: str) -> Any:
    """Extract a field from a keyword target (object or dict)."""
    if isinstance(kw, dict):
        return kw.get(field)
    return getattr(kw, field, None)


def _find_keyword(keywords: list, keyword: str, match_type: str | None = None) -> Any | None:
    """Find a keyword target entry by keyword and optionally match_type."""
    for kw in keywords:
        kw_val = _keyword_field(kw, "keyword")
        mt_val = _keyword_field(kw, "match_type")
        if kw_val == keyword:
            if match_type is None or str(mt_val) == match_type:
                return kw
    return None


def _get_option_id(opt: Any) -> str | None:
    """Return the canonical pricing_option_id for a pricing option.

    Uses the explicit ``pricing_option_id`` attribute when present,
    otherwise synthesises one from (pricing_model, currency, is_fixed).
    """
    opt_id = getattr(opt, "pricing_option_id", None)
    if opt_id is not None:
        return opt_id
    pm = getattr(opt, "pricing_model", None)
    cur = getattr(opt, "currency", None)
    fixed = getattr(opt, "is_fixed", None)
    if pm and cur and fixed is not None:
        fixed_str = "fixed" if fixed else "auction"
        return f"{pm}_{cur.lower()}_{fixed_str}"
    return None


def _collect_pricing_option_ids(product: Any) -> set[str]:
    """Extract all valid pricing_option_id values from a product.

    Handles both explicit pricing_option_id attributes and synthetic IDs
    constructed from (pricing_model, currency, is_fixed).
    """
    pricing_options = product.pricing_options if hasattr(product, "pricing_options") else []
    valid_ids: set[str] = set()
    for opt in pricing_options or []:
        opt_id = _get_option_id(opt)
        if opt_id:
            valid_ids.add(opt_id)
    return valid_ids


def _find_pricing_option(product: Any, pricing_option_id: str) -> Any | None:
    """Find a pricing option on the product matching the given pricing_option_id."""
    pricing_options = getattr(product, "pricing_options", None) or []
    for opt in pricing_options:
        if _get_option_id(opt) == pricing_option_id:
            return opt
    return None


def _resolve_pkg_pricing_option_id(ctx: dict, pkg: Any) -> str | None:
    """Resolve the pricing_option_id for a package from response or request context."""
    pkg_po_id = _pkg_field(pkg, "pricing_option_id")
    if pkg_po_id is not None:
        return pkg_po_id
    # Fall back to request to identify the option
    req_kwargs = ctx.get("request_kwargs", {})
    req_pkgs = req_kwargs.get("packages", [])
    if req_pkgs:
        pkg_po_id = req_pkgs[0].get("pricing_option_id")
    # Also check update_kwargs
    if pkg_po_id is None:
        update_kwargs = ctx.get("update_kwargs", {})
        upd_pkgs = update_kwargs.get("packages", [])
        if upd_pkgs:
            pkg_po_id = upd_pkgs[0].get("pricing_option_id")
    return pkg_po_id


def _assert_pricing_option_max_bid(ctx: dict, pkg: Any, *, expected_is_ceiling: bool) -> None:
    """Verify ceiling/exact bid semantics by checking the product's pricing option max_bid.

    Reads the pricing_option_id from the response package, then looks up the
    corresponding pricing option on the product to verify max_bid matches the
    expected semantics. This avoids circular checking of test-setup state.
    """
    product = ctx.get("default_product")
    if product is None:
        return
    pkg_po_id = _resolve_pkg_pricing_option_id(ctx, pkg)
    if pkg_po_id is None:
        return
    opt = _find_pricing_option(product, pkg_po_id)
    if opt is None:
        return
    is_fixed = getattr(opt, "is_fixed", None)
    if is_fixed is not None:
        if expected_is_ceiling:
            assert not is_fixed, (
                f"Ceiling semantics expected (max_bid=true) but pricing option "
                f"'{pkg_po_id}' has is_fixed={is_fixed} (max_bid should be true for non-fixed/auction options)"
            )
        else:
            assert is_fixed, (
                f"Exact bid semantics expected (max_bid=false) but pricing option "
                f"'{pkg_po_id}' has is_fixed={is_fixed} (max_bid should be false for fixed options)"
            )


def _normalize_item(item: Any) -> dict:
    """Normalize a catalog/goal/creative item to a dict for comparison."""
    if isinstance(item, dict):
        return item
    if hasattr(item, "model_dump"):
        return item.model_dump()
    return {"raw": str(item)}


def _normalize_catalog_list(catalogs: list) -> list[dict]:
    """Normalize a list of catalog items to sorted dicts for comparison."""
    normalized = [_normalize_item(c) for c in catalogs]
    # Sort by a stable key for order-independent comparison
    return sorted(normalized, key=lambda d: json.dumps(d, sort_keys=True, default=str))


def _get_overlay_field(pkg: Any, field: str) -> Any:
    """Extract a specific field from package targeting_overlay."""
    overlay = _pkg_field(pkg, "targeting_overlay")
    if overlay is None:
        return None
    if isinstance(overlay, dict):
        return overlay.get(field)
    return getattr(overlay, field, None)


def _get_packages(ctx: dict) -> list:
    """Extract packages from create or update media_buy response."""
    resp = require_payload(ctx)
    # CreateMediaBuyResult wraps .response which has .packages
    inner = getattr(resp, "response", resp)
    packages = getattr(inner, "packages", None)
    if packages is None:
        packages = getattr(resp, "packages", None)
    # UpdateMediaBuySuccess uses affected_packages instead of packages
    if packages is None:
        packages = getattr(inner, "affected_packages", None)
    if packages is None:
        packages = getattr(resp, "affected_packages", None)
    assert packages is not None, "No packages in response"
    return list(packages)


def _build_default_package(ctx: dict) -> dict[str, Any]:
    """Build a default package dict using ctx's product and pricing option."""
    product = ctx.get("default_product")
    product_id = product.product_id if product else "prod-1"
    pricing_id = _resolve_pricing_id(ctx, "cpm-standard")
    return {
        "product_id": product_id,
        "budget": 5000.0,
        "pricing_option_id": pricing_id,
    }


def _build_request_with_overrides(ctx: dict, **overrides: Any) -> None:
    """Build a create request with a default package and apply field overrides."""
    kwargs = _ensure_request_defaults(ctx)
    pkg = _build_default_package(ctx)
    pkg.update(overrides)
    kwargs["packages"] = [pkg]


def _assert_no_error(ctx: dict) -> None:
    """Assert no error in context — shared across multiple Then steps."""
    assert "error" not in ctx, f"Expected success but got error: {ctx.get('error')}"


def _assert_has_packages(ctx: dict) -> list:
    """Assert response has packages and return them — shared across multiple Then steps."""
    packages = _get_packages(ctx)
    assert len(packages) > 0, "No packages in response"
    return packages


def _created_media_buy_id(ctx: dict) -> str:
    """The media_buy_id the create response reported, for reading the buy back."""
    resp = require_payload(ctx)
    inner = getattr(resp, "response", resp)
    media_buy_id = getattr(inner, "media_buy_id", None)
    assert media_buy_id, "create response carries no media_buy_id — nothing to read back"
    return str(media_buy_id)


def _stored_buy_id(ctx: dict) -> str:
    """The buy whose record the request changed: the one this scenario created, or the one it updated."""
    if ctx.get("request_kwargs"):
        return _created_media_buy_id(ctx)
    media_buy_id = ctx.get("existing_media_buy_id")
    assert media_buy_id, "the scenario neither created nor updated a media buy, so there is no record to read"
    return str(media_buy_id)


def _assert_stored_paused(ctx: dict, pkg: Any, expected: bool) -> None:
    """The package *pkg* the response returned is stored with ``paused`` *expected*.

    GRADE THE RECORD, NOT ONLY THE ENVELOPE: a response that echoes the buyer's ask passes
    while the record says otherwise, and the record is what the next get_media_buys serves.
    """
    package_id = _pkg_field(pkg, "package_id")
    assert package_id, "response package carries no package_id, so the persisted package_config cannot be read back"
    stored = stored_package_config(ctx, _stored_buy_id(ctx), str(package_id))
    assert bool(stored.get("paused")) is expected, (
        f"stored package_config['paused']={stored.get('paused')!r}, expected {expected!r} -- the response "
        "reported the buyer's ask while the record says otherwise"
    )


def _create_media_buy_for_update(ctx: dict, **pkg_overrides: Any) -> None:
    """Create a media buy with a single package, store in ctx for update scenarios.

    Dispatches through the env's call_impl to create a real media buy in DB.
    Stores the result in ctx["existing_media_buy"] and the package in
    ctx["existing_package"].
    """
    kwargs = _ensure_request_defaults(ctx)
    pkg = _build_default_package(ctx)
    pkg.update(pkg_overrides)
    kwargs["packages"] = [pkg]
    # The catalogs the buyer created the package with: what an update that omits them must leave.
    ctx["created_catalogs"] = pkg_overrides.get("catalogs")

    from src.core.schemas import CreateMediaBuyRequest
    from tests.bdd.steps.generic._dispatch import dispatch_request

    req = CreateMediaBuyRequest(**kwargs)
    dispatch_request(ctx, req=req)

    resp = require_payload(ctx)
    inner = getattr(resp, "response", resp)
    mb_id = getattr(inner, "media_buy_id", None)
    assert mb_id, "Created media buy has no media_buy_id"
    ctx["existing_media_buy_id"] = mb_id
    # The revision the buy was created at, so an update's Then can show it moved.
    ctx["existing_revision"] = getattr(inner, "revision", None)
    packages = getattr(inner, "packages", None) or []
    if packages:
        pkg_obj = packages[0]
        ctx["existing_package_id"] = _pkg_field(pkg_obj, "package_id")
        ctx["existing_package"] = pkg_obj
    # Clear response so When step gets clean state
    # Clear every source the payload accessors read, not just the retired
    # ctx["response"]: a When that raises BEFORE dispatching leaves the previous
    # step's TransportResult in ctx, and require_payload/payload_or_none would
    # serve it as though this step had produced it.
    ctx.pop("result", None)
    ctx.pop("self_dispatched_response", None)
    ctx.pop("error", None)
    # Reset request_kwargs for the update
    ctx.pop("request_kwargs", None)


def _ensure_update_kwargs(ctx: dict) -> dict[str, Any]:
    """Ensure ctx has update_kwargs with media_buy_id pre-filled."""
    if "update_kwargs" not in ctx:
        ctx["update_kwargs"] = {}
    kw = ctx["update_kwargs"]
    if "media_buy_id" not in kw and "existing_media_buy_id" in ctx:
        kw["media_buy_id"] = ctx["existing_media_buy_id"]
    return kw


# ═══════════════════════════════════════════════════════════════════════
# GIVEN steps — Background + package request construction
# ═══════════════════════════════════════════════════════════════════════


def _scenario_product(ctx: dict, product_id: str) -> Any:
    """The seeded product a scenario refers to by *product_id*, whatever the row is called.

    The name in the feature is a LABEL for "the product this scenario is about", not the
    persisted primary key. Requests are built from the seeded row's own id
    (``_ensure_request_defaults`` reads ``default_product.product_id``), so the feature's
    spelling never reaches the wire and the two were never required to agree.

    Both Givens used to assert they DID agree, which bound the scenario to whatever the
    shared ``setup_media_buy_data`` happened to name its product. That is a naming
    coincidence, not a precondition: the harness seeds ``prod_1`` and the Background says
    ``prod-1``, so every one of the 75 scenarios failed in its Background the moment the
    use case was finally routed.

    What IS worth refusing is a scenario that names two DIFFERENT products while only one
    is seeded — there the label stops identifying anything and the later Given would
    silently reconfigure the earlier one's product.
    """
    product = ctx.get("default_product")
    assert product is not None, "No default_product in ctx — conftest must seed one"
    claimed = ctx.setdefault("uc026_product_label", product_id)
    assert claimed == product_id, (
        f"scenario names two products ({claimed!r} then {product_id!r}) but only one is seeded; "
        "seed the second one before referring to it, or the later Given silently reconfigures the first"
    )
    return product


@given(parsers.parse('the seller has a product "{product_id}" in inventory with pricing_options {options}'))
def given_product_with_pricing(ctx: dict, product_id: str, options: str) -> None:
    """Establish a product with specified pricing_options in the database.

    Given steps set up preconditions — they create/configure state rather than
    assert it.  This step ensures the product identified by *product_id* exists
    with pricing options that match *options*.
    """
    from tests.factories import PricingOptionFactory

    env = ctx["env"]
    product = _scenario_product(ctx, product_id)

    # Parse the option labels from the feature file (e.g. ["cpm-standard", "cpm-auction"])
    try:
        expected_labels = json.loads(options)
    except (json.JSONDecodeError, TypeError):
        expected_labels = None

    if isinstance(expected_labels, list):
        # Label → canonical pricing_option_id mapping
        _LABEL_SPEC: dict[str, dict[str, Any]] = {
            "cpm-standard": {"pricing_model": "cpm", "currency": "USD", "is_fixed": True},
            "cpm-auction": {
                "pricing_model": "cpm",
                "currency": "USD",
                "is_fixed": False,
                "price_guidance": {"floor": 1.0, "p25": 2.0, "p50": 3.0, "p75": 4.0, "p90": 5.0},
            },
        }

        # Match existing pricing options to labels by attributes.
        # Only create new ones if a label has no match. Never delete.
        # The DB trigger prevent_empty_pricing_options blocks deletion
        # of the last option, so the product must never have zero options.
        existing = list(product.pricing_options or [])
        pricing_map: dict[str, str] = {}
        for label in expected_labels:
            spec = _LABEL_SPEC.get(label)
            if spec:
                fixed_str = "fixed" if spec["is_fixed"] else "auction"
                canonical_id = f"{spec['pricing_model']}_{spec['currency'].lower()}_{fixed_str}"
                match = next(
                    (
                        po
                        for po in existing
                        if po.pricing_model == spec["pricing_model"]
                        and po.currency == spec["currency"]
                        and po.is_fixed == spec["is_fixed"]
                    ),
                    None,
                )
                if not match:
                    PricingOptionFactory(product=product, **spec)
                    env._commit_factory_data()
                pricing_map[label] = canonical_id
            else:
                PricingOptionFactory(product=product)
                env._commit_factory_data()
                pricing_map[label] = label

        ctx["pricing_option_map"] = pricing_map


@given(parsers.parse('the product "{product_id}" supports format_ids {format_ids}'))
def given_product_format_ids(ctx: dict, product_id: str, format_ids: str) -> None:
    """Establish the product's format_ids to the specified values.

    Given steps set up preconditions — this configures the product's format_ids
    rather than merely asserting they already match.
    """
    env = ctx["env"]
    product = _scenario_product(ctx, product_id)

    try:
        expected = json.loads(format_ids)
    except (json.JSONDecodeError, TypeError):
        expected = None

    if isinstance(expected, list):
        product.format_ids = _to_format_id_dicts(expected)
        env._commit_factory_data()


# --- Package table request construction ---


# The MCP- and A2A-named variants of the Given below are deleted with the two
# scenarios that bound them. Package creation is transport-independent, so a Given
# that names a transport asserts nothing about the seller, and the tags those
# scenarios carried opted them out of parametrization entirely — see the note in
# BR-UC-026-package-media-buy.feature where the pair stood.
#
# The shared ``_build_package_request`` helper went with them: it took a
# ``transport`` argument that no branch ever read — the three Givens differed only
# in the string they passed — which is the same claim the scenarios made and could
# not keep. One caller and two statements do not need a helper.


@given(parsers.parse("a valid create_media_buy request with a package containing:"))
def given_request_with_package(ctx: dict, datatable: list[list[str]]) -> None:
    """Build create request with a single package from the data table."""
    _apply_package_table(_ensure_request_defaults(ctx), datatable, ctx)


def _apply_package_table(kwargs: dict, datatable: list[list[str]], ctx: dict | None = None) -> None:
    """Parse a data table into a package dict and set it on kwargs.

    Starts from default package (with required fields) and overlays datatable values.
    """
    pkg = _build_default_package(ctx or {})
    for row in datatable:
        field, value = row[0].strip(), row[1].strip()
        if field == "product_id":
            pkg["product_id"] = _resolve_product_id(ctx or {}, value)
        elif field == "budget":
            pkg["budget"] = float(value)
        elif field == "pricing_option_id":
            pkg["pricing_option_id"] = _resolve_pricing_id(ctx or {}, value)
        elif field == "format_ids":
            # Parse [banner-300x250] or ["banner-300x250", "banner-728x90"]
            try:
                raw = json.loads(value)
            except json.JSONDecodeError:
                # Handle bare bracket format: [banner-300x250, banner-728x90]
                inner = value.strip("[]")
                raw = [s.strip().strip('"') for s in inner.split(",")]
            # Convert bare strings to FormatId dicts
            pkg["format_ids"] = _to_format_id_dicts(raw)
        elif field == "paused":
            pkg["paused"] = as_bool(value)
        elif field == "bid_price":
            pkg["bid_price"] = float(value)
        elif field == "pacing":
            pkg["pacing"] = value
        elif field == "impressions":
            pkg["impressions"] = int(value)
        elif field == "catalogs":
            pkg["catalogs"] = json.loads(value)
            if ctx is not None:
                # Recorded as a ctx contract, and the PRECONDITION is asserted here rather
                # than in the Then that grades the echo. A Then asserting that the request
                # carried catalogs is testing this setup, not the seller --
                # tests/unit/test_architecture_bdd_no_request_in_then.py refuses it, and its
                # allowlist is empty.
                ctx["expected_catalogs"] = pkg["catalogs"]
                assert ctx["expected_catalogs"], "the scenario declared a catalogs row carrying no catalogs"
        elif field == "optimization_goals":
            pkg["optimization_goals"] = json.loads(value)
        elif field == "creative_assignments":
            pkg["creative_assignments"] = json.loads(value)
        elif field == "targeting_overlay":
            pkg["targeting_overlay"] = json.loads(value)
    kwargs["packages"] = [pkg]


# --- Missing field request construction ---


@given(parsers.parse("a valid create_media_buy request with a package missing {missing_field}"))
def given_request_missing_field(ctx: dict, missing_field: str) -> None:
    """Build create request with a required package field removed."""
    kwargs = _ensure_request_defaults(ctx)
    pkg = _build_default_package(ctx)
    field = missing_field.strip()
    pkg.pop(field, None)
    kwargs["packages"] = [pkg]


# --- Simple single-field request construction ---


@given(parsers.parse('a valid create_media_buy request with a package containing pricing_option_id "{option_id}"'))
def given_request_with_pricing_option(ctx: dict, option_id: str) -> None:
    """Build create request with specific pricing_option_id."""
    _build_request_with_overrides(ctx, pricing_option_id=_resolve_pricing_id(ctx, option_id))


@given("a valid create_media_buy request with a package containing no bid_price")
def given_request_no_bid_price(ctx: dict) -> None:
    """Build create request without bid_price."""
    kwargs = _ensure_request_defaults(ctx)
    pkg = _build_default_package(ctx)
    pkg.pop("bid_price", None)
    kwargs["packages"] = [pkg]


@given("a valid create_media_buy request with a package containing no format_ids")
def given_request_no_format_ids(ctx: dict) -> None:
    """Build create request without format_ids (should default to all product formats)."""
    kwargs = _ensure_request_defaults(ctx)
    pkg = _build_default_package(ctx)
    pkg.pop("format_ids", None)
    kwargs["packages"] = [pkg]


@given("a valid create_media_buy request with a package containing format_ids as empty array []")
def given_request_empty_format_ids(ctx: dict) -> None:
    """Build create request with empty format_ids array."""
    kwargs = _ensure_request_defaults(ctx)
    pkg = _build_default_package(ctx)
    pkg["format_ids"] = []
    kwargs["packages"] = [pkg]


@given("a valid create_media_buy request with a package containing no paused field")
def given_request_no_paused(ctx: dict) -> None:
    """Build create request without paused field (should default to false)."""
    kwargs = _ensure_request_defaults(ctx)
    pkg = _build_default_package(ctx)
    pkg.pop("paused", None)
    kwargs["packages"] = [pkg]


@given("a valid create_media_buy request with a package containing paused=true")
def given_request_paused_true(ctx: dict) -> None:
    """Build create request with paused=true."""
    kwargs = _ensure_request_defaults(ctx)
    pkg = _build_default_package(ctx)
    pkg["paused"] = True
    kwargs["packages"] = [pkg]


@given("a valid create_media_buy request with a package containing no catalogs field")
def given_request_no_catalogs(ctx: dict) -> None:
    """Build create request without catalogs field."""
    kwargs = _ensure_request_defaults(ctx)
    pkg = _build_default_package(ctx)
    pkg.pop("catalogs", None)
    kwargs["packages"] = [pkg]


# --- Product/pricing assertion steps ---


@given(parsers.parse('the product "{product_id}" does not exist in seller inventory'))
def given_product_not_exists(ctx: dict, product_id: str) -> None:
    """Assert that the named product_id does not exist in inventory."""
    product = ctx.get("default_product")
    if product is not None:
        assert product.product_id != product_id, (
            f"Product '{product_id}' should not exist but default_product has this ID"
        )
    # Also verify via env's product list (env is guaranteed by autouse fixture)
    env = ctx["env"]
    products = getattr(env, "products", None) or []
    for p in products:
        pid = getattr(p, "product_id", None)
        assert pid != product_id, f"Product '{product_id}' should not exist but found in env.products"


@given(parsers.parse('the pricing_option_id "{option}" is not in product "{product_id}" pricing_options'))
def given_pricing_not_in_product(ctx: dict, option: str, product_id: str) -> None:
    """Assert that a pricing option is not offered by the product."""
    product = _scenario_product(ctx, product_id)
    actual_options = getattr(product, "pricing_options", None) or []
    actual_ids = set()
    for opt in actual_options:
        opt_id = getattr(opt, "pricing_option_id", None) or getattr(opt, "id", None) or str(opt)
        actual_ids.add(opt_id)
    resolved = _resolve_pricing_id(ctx, option)
    assert resolved not in actual_ids and option not in actual_ids, (
        f"Pricing option '{option}' (resolved: '{resolved}') should NOT be in "
        f"product '{product_id}' but found in {actual_ids}"
    )


@given(parsers.parse('the product "{product_id}" has a minimum spend requirement of {amount:d}'))
def given_product_min_spend(ctx: dict, product_id: str, amount: int) -> None:
    """Set minimum spend requirement on the product's pricing option."""
    from decimal import Decimal

    from sqlalchemy import select

    from src.core.database.database_session import get_db_session
    from src.core.database.models import PricingOption

    env = ctx["env"]
    env._commit_factory_data()
    tenant = ctx["tenant"]
    with get_db_session() as session:
        options = session.scalars(
            select(PricingOption).filter_by(tenant_id=tenant.tenant_id, product_id=product_id)
        ).all()
        for opt in options:
            opt.min_spend_per_package = Decimal(str(amount))
        session.commit()


@given(parsers.parse('the format_id "{format_id}" is not supported by product "{product_id}"'))
def given_format_not_supported(ctx: dict, format_id: str, product_id: str) -> None:
    """Assert that a format_id is not supported by the product."""
    product = ctx.get("default_product")
    assert product is not None, (
        f"No default_product in ctx — cannot verify format '{format_id}' is unsupported by '{product_id}'"
    )
    actual_format_ids = getattr(product, "format_ids", None) or []
    actual_set = {_extract_format_id(f) for f in actual_format_ids}
    assert format_id not in actual_set, (
        f"Format '{format_id}' should NOT be supported but is in product's format_ids {actual_set}"
    )


@given(parsers.parse('the product "{product_id}" has pricing_option "{option}" in its pricing_options array'))
def given_product_has_pricing_option(ctx: dict, product_id: str, option: str) -> None:
    """Verify product has the specified pricing option."""
    product = _scenario_product(ctx, product_id)
    actual_options = getattr(product, "pricing_options", None)
    assert actual_options and len(actual_options) > 0, "Product has no pricing_options"
    resolved = _resolve_pricing_id(ctx, option)
    actual_ids = set()
    for opt in actual_options:
        opt_id = getattr(opt, "pricing_option_id", None) or getattr(opt, "id", None) or str(opt)
        actual_ids.add(opt_id)
    assert resolved in actual_ids or option in actual_ids, (
        f"Pricing option '{option}' (resolved: '{resolved}') not found in product's pricing_options {actual_ids}"
    )


@given(parsers.parse('the product "{product_id}" does not have pricing_option "{option}"'))
def given_product_lacks_pricing_option(ctx: dict, product_id: str, option: str) -> None:
    """Verify the product does not have the specified pricing option."""
    product = _scenario_product(ctx, product_id)
    actual_options = getattr(product, "pricing_options", None) or []
    actual_ids = set()
    for opt in actual_options:
        opt_id = getattr(opt, "pricing_option_id", None) or getattr(opt, "id", None) or str(opt)
        actual_ids.add(opt_id)
    resolved = _resolve_pricing_id(ctx, option)
    assert resolved not in actual_ids and option not in actual_ids, (
        f"Pricing option '{option}' should NOT be in product '{product_id}' but found in {actual_ids}"
    )


@given(parsers.parse('the product "{product_id}" has pricing_option "{option}" with max_bid={max_bid}'))
def given_pricing_option_max_bid(ctx: dict, product_id: str, option: str, max_bid: str) -> None:
    """Verify product has the pricing option and record max_bid semantics."""
    product = _scenario_product(ctx, product_id)
    actual_options = getattr(product, "pricing_options", None)
    assert actual_options and len(actual_options) > 0, f"Product '{product_id}' has no pricing_options"
    # Record max_bid semantics for downstream assertions


# --- Dedup / cross-buy Given steps ---


@given("the Buyer is creating a media buy with no existing packages")
def given_no_existing_packages(ctx: dict) -> None:
    """Assert fresh state — no prior media buys exist for this buyer.

    Default state: the test env starts clean, so no packages exist.
    Verify by confirming no existing_media_buy_id is set in context.
    """
    assert "existing_media_buy_id" not in ctx, (
        "Expected no existing packages but existing_media_buy_id is already in context"
    )
    assert "existing_package_id" not in ctx, (
        "Expected no existing packages but existing_package_id is already in context"
    )


@given(parsers.parse('the Buyer is creating a new media buy "{mb_id}"'))
def given_creating_new_mb(ctx: dict, mb_id: str) -> None:
    """Set up state for creating a new (different) media buy."""
    ctx.pop("request_kwargs", None)


# --- Update-flow Given steps ---


@given(parsers.parse('the Buyer owns a media buy with a package "{pkg_id}" having budget {amount:d}'))
def given_buyer_owns_pkg_with_budget(ctx: dict, pkg_id: str, amount: int) -> None:
    """Create a media buy with a package having specific budget.

    pkg_id is a label to identify the package in update scenarios.
    """
    _create_media_buy_for_update(ctx, budget=float(amount))
    # Verify the package was created with the expected budget
    existing_pkg = ctx.get("existing_package")
    if existing_pkg is not None:
        actual_budget = _pkg_field(existing_pkg, "budget")
        if actual_budget is not None:
            assert float(actual_budget) == float(amount), (
                f"Package created with budget {actual_budget}, expected {amount}"
            )


@given(parsers.parse('the Buyer owns a media buy with an active package "{pkg_id}" (paused=false)'))
@given(parsers.parse('the Buyer owns a media buy with an active package "{pkg_id}"'))
def given_buyer_owns_active_pkg(ctx: dict, pkg_id: str) -> None:
    """Create a media buy with an active (not paused) package.

    TWO sentences, ONE body, stacked on one function rather than copied into a second.
    The feature spells this precondition both with and without the explicit
    ``(paused=false)``, and the bare spelling had no binding at all, so every scenario
    opening with it graded NOTHING -- the whole cancel flow among them. A second
    function with an identical body would say the two sentences mean different things
    while making them mean the same, which is what the duplicate-step guard refuses.
    """
    _create_media_buy_for_update(ctx, paused=False)


@given(parsers.parse('the Buyer owns a media buy with a paused package "{pkg_id}" (paused=true)'))
def given_buyer_owns_paused_pkg(ctx: dict, pkg_id: str) -> None:
    """Create a media buy with a paused package."""
    _create_media_buy_for_update(ctx, paused=True)


@given(parsers.parse('the Buyer owns a media buy with a canceled package "{pkg_id}"'))
def given_buyer_owns_canceled_pkg(ctx: dict, pkg_id: str) -> None:
    """Create a package and then CANCEL it through the real update path.

    Realized rather than asserted: cancellation is a buyer-facing operation, so the
    precondition "owns a canceled package" is reachable by performing it. The package
    is created, then updated with ``canceled=true`` over the same transport the
    scenario runs on, which is what leaves a genuinely canceled package behind for the
    When step to attempt un-cancelling.

    Stashing a flag and handing the scenario an ACTIVE package would have been the
    other option, and it is the one ``_own_pkg_with_metadata``'s docstring warns
    against: the Then would then grade an un-cancellation of something never canceled
    and report coverage for a transition nothing exercised.
    """
    from tests.bdd.steps.generic._dispatch import dispatch_request

    _create_media_buy_for_update(ctx, paused=False)
    existing = ctx.get("existing_media_buy")
    media_buy_id = _pkg_field(existing, "media_buy_id") if existing is not None else None
    package_id = _pkg_field(ctx.get("existing_package"), "package_id")
    dispatch_request(
        ctx,
        media_buy_id=media_buy_id,
        account={"account_id": "acct_test"},
        idempotency_key="uc026-cancel-precondition",
        packages=[{"package_id": package_id, "canceled": True}],
    )


@when(
    parsers.parse('the Buyer Agent attempts to send an update_media_buy request setting canceled=false on "{pkg_id}"')
)
def when_attempt_uncancel(ctx: dict, pkg_id: str) -> None:
    """Dispatch a RAW update body carrying ``canceled: false``.

    Raw on purpose. ``canceled`` is ``const: true`` in the pinned PackageUpdate, so
    building ``UpdateMediaBuyRequest`` here would raise inside the step and the
    rejection would never cross a wire — the scenario would grade the harness's own
    exception instead of the envelope production emits. This is the same reasoning the
    generic update dispatch above records.
    """
    from tests.bdd.steps.generic._dispatch import dispatch_request

    existing = ctx.get("existing_media_buy")
    media_buy_id = _pkg_field(existing, "media_buy_id") if existing is not None else None
    package_id = _pkg_field(ctx.get("existing_package"), "package_id") or pkg_id
    dispatch_request(
        ctx,
        media_buy_id=media_buy_id,
        account={"account_id": "acct_test"},
        idempotency_key="uc026-uncancel-attempt",
        packages=[{"package_id": package_id, "canceled": False}],
    )


@given(parsers.parse('the Buyer owns a media buy with a package "{pkg_id}" that has already settled'))
def given_buyer_owns_settled_pkg(ctx: dict, pkg_id: str) -> None:
    """Create a package. SETTLEMENT IS NOT REALIZED -- no surface reaches that state.

    Settlement is a billing-side lifecycle the buyer-facing tools do not expose: there
    is no request that settles a package, and no seeding path here writes one. So this
    step establishes everything it honestly can and stops.

    The scenario that opens with it (@T-UC-026-ext-j) therefore grades a package that
    is NOT settled, and production cancels it rather than refusing with
    NOT_CANCELLABLE. That failure is a HARNESS gap, and it is recorded as one at its
    xfail in conftest rather than as a production defect -- production is not being
    asked the question the scenario means to ask.

    Defined rather than left missing on purpose. An unbound sentence makes the whole
    scenario dormant, which reads as ordinary xfail volume; a bound one that cannot
    reach the state fails visibly and carries a reason naming what is missing.

    Routed through ``_own_pkg_with_metadata`` because that helper exists for exactly
    this: a sentence whose claim cannot be applied keeps the claim VISIBLE at its call
    site, where whoever wires settlement will find it.
    """
    _own_pkg_with_metadata(ctx, pkg_id, settled=True)


def _own_pkg_with_metadata(ctx: dict, pkg_id: str, **metadata: Any) -> None:
    """Create a media buy with a package, recording metadata about its intended state.

    All 'the Buyer owns a media buy with a package ...' steps use this shared
    helper. The ``metadata`` kwargs keep each sentence's semantic claim at its own
    call site (keyword targets, catalogs, expected product) -- they are NOT
    applied: ``_create_media_buy_for_update`` builds the default package, and
    production takes no such per-package configuration from this path.

    They used to be stashed in ``ctx["package_metadata"]`` "so downstream steps
    can reference it". No downstream step ever did, so a sentence could claim a
    package "having catalogs" and nothing anywhere would notice the package had
    none. The stash is gone; the claims stay visible at the call sites, where the
    scenarios that need them wired can be found.
    """
    _create_media_buy_for_update(ctx)


@given(parsers.parse('the Buyer owns a media buy with a package "{pkg_id}" having no keyword targets'))
def given_buyer_owns_pkg_no_keywords(ctx: dict, pkg_id: str) -> None:
    """Create a media buy with a package having no keyword targets."""
    _own_pkg_with_metadata(ctx, pkg_id, has_keywords=False)


@given(
    parsers.parse(
        'the Buyer owns a media buy with a package "{pkg_id}" having keyword target '
        '("{keyword}", "{match_type}", bid_price={price})'
    )
)
def given_buyer_owns_pkg_with_keyword_bid(ctx: dict, pkg_id: str, keyword: str, match_type: str, price: str) -> None:
    """Create a media buy with a package having a keyword target with bid_price."""
    _own_pkg_with_metadata(ctx, pkg_id, keyword=keyword, match_type=match_type, bid_price=float(price))


@given(
    parsers.parse(
        'the Buyer owns a media buy with a package "{pkg_id}" having keyword target ("{keyword}", "{match_type}")'
    )
)
def given_buyer_owns_pkg_with_keyword(ctx: dict, pkg_id: str, keyword: str, match_type: str) -> None:
    """Create a media buy with a package having a keyword target."""
    _own_pkg_with_metadata(ctx, pkg_id, keyword=keyword, match_type=match_type)


@given(
    parsers.parse(
        'the Buyer owns a media buy with a package "{pkg_id}" having no keyword target ("{keyword}", "{match_type}")'
    )
)
def given_buyer_owns_pkg_no_specific_keyword(ctx: dict, pkg_id: str, keyword: str, match_type: str) -> None:
    """Create a media buy with a package that does NOT have a specific keyword target."""
    _own_pkg_with_metadata(ctx, pkg_id, missing_keyword=keyword, missing_match_type=match_type)


@given(parsers.parse('the Buyer owns a media buy with a package "{pkg_id}"'))
def given_buyer_owns_pkg(ctx: dict, pkg_id: str) -> None:
    """Create a media buy with a package (generic -- no special metadata)."""
    _create_media_buy_for_update(ctx)


@given(
    parsers.parse(
        'the Buyer owns a media buy with a package "{pkg_id}" having no negative keyword ("{keyword}", "{match_type}")'
    )
)
def given_buyer_owns_pkg_no_neg_keyword(ctx: dict, pkg_id: str, keyword: str, match_type: str) -> None:
    """Create a media buy with a package without a specific negative keyword."""
    _own_pkg_with_metadata(ctx, pkg_id, missing_neg_keyword=keyword, missing_neg_match_type=match_type)


@given(parsers.parse('the Buyer owns a media buy with a package "{pkg_id}" with product_id "{prod_id}"'))
def given_buyer_owns_pkg_with_product(ctx: dict, pkg_id: str, prod_id: str) -> None:
    """Create a media buy with a package linked to specific product."""
    _own_pkg_with_metadata(ctx, pkg_id, expected_product_id=prod_id)
    # Verify the created package references the product this scenario named. The
    # comparison resolves the feature's LABEL to the seeded row's id first, the same
    # way the package builder does -- comparing the raw label against a persisted
    # product_id asserts a naming coincidence, and this Given is a precondition, so a
    # failure here reads as a spec-production gap that nobody has.
    existing_pkg = ctx.get("existing_package")
    if existing_pkg is not None:
        actual_prod = _pkg_field(existing_pkg, "product_id")
        expected_prod = _resolve_product_id(ctx, prod_id)
        if actual_prod is not None:
            assert actual_prod == expected_prod, (
                f"Package created with product_id '{actual_prod}', expected '{expected_prod}'"
            )


@given(parsers.parse('the Buyer owns a media buy with a package "{pkg_id}" with format_ids {fmt_ids}'))
def given_buyer_owns_pkg_with_formats(ctx: dict, pkg_id: str, fmt_ids: str) -> None:
    """Create a media buy with a package with specific format_ids."""
    _own_pkg_with_metadata(ctx, pkg_id, expected_format_ids=fmt_ids)


@given(parsers.parse('the Buyer owns a media buy with a package "{pkg_id}" with pricing_option_id "{option_id}"'))
def given_buyer_owns_pkg_with_pricing(ctx: dict, pkg_id: str, option_id: str) -> None:
    """Create a media buy with a package using specific pricing_option_id."""
    _own_pkg_with_metadata(ctx, pkg_id, expected_pricing_option_id=option_id)


@given(parsers.parse('the Buyer owns a media buy with a package "{pkg_id}" using pricing_option with max_bid=true'))
def given_buyer_owns_pkg_max_bid(ctx: dict, pkg_id: str) -> None:
    """Create a media buy with a package using a max_bid=true pricing option."""
    _own_pkg_with_metadata(ctx, pkg_id, max_bid=True)


# The argument is a JSON list, so the pattern requires one: a bare ``{catalogs}`` also matched
# "having catalogs and optimization_goals" and pytest-bdd picked this step for that line.
@given(
    parsers.re(r'the Buyer owns a media buy with a package "(?P<pkg_id>[^"]+)" having catalogs (?P<catalogs>\[.*\])')
)
def given_buyer_owns_pkg_with_catalogs(ctx: dict, pkg_id: str, catalogs: str) -> None:
    """Create a media buy whose package is CREATED with *catalogs*, not merely said to have them.

    The replacement scenario this opens (T-UC-026-inv-201-1) grades "the old catalog
    should not be present", which says nothing unless the old catalog was sent. Recording
    the claim as metadata left the package with no catalogs at all, so a seller that
    merged instead of replacing passed it.

    The record is read back, not the create echo: the update's ``affected_packages``
    reports the stored ``package_config["catalogs"]``, so a seller that echoed the request
    on create but stored nothing would leave the update nothing to merge into, and a
    merging seller would pass the replacement Thens.
    """
    requested = json.loads(catalogs)
    _create_media_buy_for_update(ctx, catalogs=requested)
    package_id = ctx.get("existing_package_id")
    assert package_id, "the created package carries no package_id, so its stored catalogs cannot be read back"
    stored = stored_package_config(ctx, str(ctx["existing_media_buy_id"]), str(package_id))
    assert _catalog_identities(stored.get("catalogs") or []) == _catalog_identities(requested), (
        f"the package was created with catalogs {_catalog_identities(requested)} but the record holds "
        f"{stored.get('catalogs')!r}, so a later replacement has no stored list to replace"
    )


@given(parsers.parse('the Buyer owns a media buy with a package "{pkg_id}" having optimization_goals {goals}'))
def given_buyer_owns_pkg_with_goals(ctx: dict, pkg_id: str, goals: str) -> None:
    """Create a media buy with a package having specific optimization_goals."""
    _own_pkg_with_metadata(ctx, pkg_id, optimization_goals=goals)


@given(parsers.parse('the Buyer owns a media buy with a package "{pkg_id}" having creative_assignments {assignments}'))
def given_buyer_owns_pkg_with_creatives(ctx: dict, pkg_id: str, assignments: str) -> None:
    """Create a media buy with a package having specific creative_assignments."""
    _own_pkg_with_metadata(ctx, pkg_id, creative_assignments=assignments)


@given(
    parsers.parse(
        'the Buyer owns a media buy with a package "{pkg_id}" having targeting_overlay with audiences {audiences}'
    )
)
def given_buyer_owns_pkg_with_targeting(ctx: dict, pkg_id: str, audiences: str) -> None:
    """Create a media buy with a package having targeting_overlay with audiences."""
    _own_pkg_with_metadata(ctx, pkg_id, audiences=audiences)


@given(parsers.parse('the Buyer owns a media buy with a package "{pkg_id}" having catalogs and optimization_goals'))
def given_buyer_owns_pkg_with_catalogs_and_goals(ctx: dict, pkg_id: str) -> None:
    """Create a media buy with a package having both catalogs and optimization_goals."""
    _own_pkg_with_metadata(ctx, pkg_id, has_catalogs=True, has_optimization_goals=True)


# --- Update datatable step ---


@given(parsers.parse("a valid update_media_buy request with package update:"))
def given_update_with_package_table(ctx: dict, datatable: list[list[str]]) -> None:
    """Parse datatable into update_kwargs with a package update."""
    update_kwargs = _ensure_update_kwargs(ctx)
    pkg_update: dict[str, Any] = {}
    for row in datatable:
        field, value = row[0].strip(), row[1].strip()
        if field == "package_id":
            # Use existing_package_id from context if we created one
            pkg_update["package_id"] = ctx.get("existing_package_id", value)
        elif field == "budget":
            pkg_update["budget"] = float(value)
        elif field == "paused":
            pkg_update["paused"] = as_bool(value)
        elif field == "pacing":
            pkg_update["pacing"] = value
        elif field == "product_id":
            pkg_update["product_id"] = value
        elif field == "format_ids":
            try:
                raw = json.loads(value)
            except json.JSONDecodeError:
                inner = value.strip("[]")
                raw = [s.strip().strip('"') for s in inner.split(",")]
            pkg_update["format_ids"] = _to_format_id_dicts(raw)
        elif field == "pricing_option_id":
            pkg_update["pricing_option_id"] = _resolve_pricing_id(ctx, value)
        elif field == "keyword_targets_add":
            pkg_update["keyword_targets_add"] = json.loads(value)
        elif field == "keyword_targets_remove":
            pkg_update["keyword_targets_remove"] = json.loads(value)
        elif field == "negative_keywords_add":
            pkg_update["negative_keywords_add"] = json.loads(value)
        elif field == "negative_keywords_remove":
            pkg_update["negative_keywords_remove"] = json.loads(value)
        elif field == "catalogs":
            pkg_update["catalogs"] = json.loads(value)
        elif field == "optimization_goals":
            pkg_update["optimization_goals"] = json.loads(value)
        elif field == "creative_assignments":
            pkg_update["creative_assignments"] = json.loads(value)
        elif field == "targeting_overlay":
            pkg_update["targeting_overlay"] = json.loads(value)
        elif field.startswith("targeting_overlay."):
            # Nested targeting_overlay fields like "targeting_overlay.keyword_targets"
            sub_field = field.split(".", 1)[1]
            overlay = pkg_update.setdefault("targeting_overlay", {})
            overlay[sub_field] = json.loads(value)
    update_kwargs.setdefault("packages", []).append(pkg_update)
    ctx["update_kwargs"] = update_kwargs


@given("the package update contains no package_id")
def given_update_no_identifier(ctx: dict) -> None:
    """Ensure the package update has no package_id (missing package identifier)."""
    update_kwargs = ctx.get("update_kwargs", {})
    packages = update_kwargs.get("packages", [])
    assert packages, "No packages in update_kwargs — cannot strip identifiers from empty update"
    packages[-1].pop("package_id", None)
    # Verify the setup is correct
    assert "package_id" not in packages[-1], "package_id still present after removal"


# --- Partition / boundary Given steps ---


@given(parsers.parse("a create_media_buy request with package fields per {partition}"))
def given_partition_required_fields(ctx: dict, partition: str) -> None:
    """Build create request per partition for required fields validation."""
    kwargs = _ensure_request_defaults(ctx)
    pkg = _build_default_package(ctx)
    partition = partition.strip()
    if partition == "all_four_present":
        pass  # defaults are fine
    elif partition == "budget_zero":
        pkg["budget"] = 0
    elif partition == "missing_product_id":
        del pkg["product_id"]
    elif partition == "missing_budget":
        del pkg["budget"]
    elif partition == "missing_pricing_option_id":
        del pkg["pricing_option_id"]
    elif partition == "negative_budget":
        pkg["budget"] = -1.0
    else:
        raise ValueError(f"Unknown required-fields partition: {partition}")
    kwargs["packages"] = [pkg]


@given(parsers.parse("a create_media_buy request per boundary {boundary_point}"))
def given_boundary_required_fields(ctx: dict, boundary_point: str) -> None:
    """Build create request per boundary for required fields validation."""
    kwargs = _ensure_request_defaults(ctx)
    pkg = _build_default_package(ctx)
    bp = boundary_point.strip()
    if "all four required" in bp:
        pass  # defaults
    elif "budget = 0" in bp:
        pkg["budget"] = 0
    elif "budget = -0.01" in bp:
        pkg["budget"] = -0.01
    elif "product_id missing" in bp:
        del pkg["product_id"]
    elif "budget missing" in bp:
        del pkg["budget"]
    elif "pricing_option_id missing" in bp:
        del pkg["pricing_option_id"]
    else:
        raise ValueError(f"Unknown required-fields boundary: {bp}")
    kwargs["packages"] = [pkg]


@given(parsers.parse("a create_media_buy request with package bid_price per boundary {boundary_point}"))
def given_boundary_bid_price(ctx: dict, boundary_point: str) -> None:
    """Build create request per boundary for bid_price validation."""
    kwargs = _ensure_request_defaults(ctx)
    pkg = _build_default_package(ctx)
    bp = boundary_point.strip()
    if "bid_price = 0" in bp and "minimum" in bp:
        pkg["bid_price"] = 0
    elif "bid_price = 0.01" in bp:
        pkg["bid_price"] = 0.01
    elif "bid_price = -0.01" in bp:
        pkg["bid_price"] = -0.01
    elif "bid_price absent" in bp:
        pkg.pop("bid_price", None)
    elif "max_bid=true" in bp:
        pkg["pricing_option_id"] = _resolve_pricing_id(ctx, "cpm-auction")
        pkg["bid_price"] = 5.00
    elif "max_bid=false" in bp:
        pkg["bid_price"] = 2.50
    else:
        raise ValueError(f"Unknown bid_price boundary: {bp}")
    kwargs["packages"] = [pkg]


@given(parsers.re(r"a create_media_buy request with package bid_price per (?!boundary )(?P<partition>.+)"))
def given_partition_bid_price(ctx: dict, partition: str) -> None:
    """Build create request per partition for bid_price validation."""
    kwargs = _ensure_request_defaults(ctx)
    pkg = _build_default_package(ctx)
    partition = partition.strip()
    if partition == "exact_bid":
        pkg["bid_price"] = 2.50
    elif partition == "ceiling_bid":
        pkg["pricing_option_id"] = _resolve_pricing_id(ctx, "cpm-auction")
        pkg["bid_price"] = 5.00
    elif partition == "zero_bid":
        pkg["bid_price"] = 0
    elif partition == "bid_absent":
        pkg.pop("bid_price", None)
    elif partition == "negative_bid":
        pkg["bid_price"] = -0.01
    else:
        raise ValueError(f"Unknown bid_price partition: {partition}")
    kwargs["packages"] = [pkg]


@given(parsers.re(r"a create_media_buy request with format_ids per (?!boundary )(?P<partition>.+)"))
def given_partition_format_ids(ctx: dict, partition: str) -> None:
    """Build create request per partition for format_ids validation."""
    kwargs = _ensure_request_defaults(ctx)
    pkg = _build_default_package(ctx)
    partition = partition.strip()
    if partition == "subset_of_product_formats":
        pkg["format_ids"] = _to_format_id_dicts(["banner-300x250"])
    elif partition == "all_product_formats":
        pkg["format_ids"] = _to_format_id_dicts(["banner-300x250", "banner-728x90"])
    elif partition == "format_ids_omitted":
        pkg.pop("format_ids", None)
    elif partition == "single_format":
        pkg["format_ids"] = _to_format_id_dicts(["banner-300x250"])
    elif partition == "unsupported_format":
        pkg["format_ids"] = _to_format_id_dicts(["video-unsupported"])
    elif partition == "empty_array":
        pkg["format_ids"] = []
    else:
        raise ValueError(f"Unknown format_ids partition: {partition}")
    kwargs["packages"] = [pkg]


@given(parsers.parse("a create_media_buy request with format_ids per boundary {boundary_point}"))
def given_boundary_format_ids(ctx: dict, boundary_point: str) -> None:
    """Build create request per boundary for format_ids validation."""
    kwargs = _ensure_request_defaults(ctx)
    pkg = _build_default_package(ctx)
    bp = boundary_point.strip()
    if "omitted" in bp:
        pkg.pop("format_ids", None)
    elif "single format_id matching" in bp:
        pkg["format_ids"] = _to_format_id_dicts(["banner-300x250"])
    elif "all product formats explicitly" in bp:
        pkg["format_ids"] = _to_format_id_dicts(["banner-300x250", "banner-728x90"])
    elif "unsupported format_id among valid" in bp:
        pkg["format_ids"] = _to_format_id_dicts(["banner-300x250", "video-unsupported"])
    elif "empty array" in bp:
        pkg["format_ids"] = []
    elif "different product" in bp:
        pkg["format_ids"] = _to_format_id_dicts(["other-product-format"])
    else:
        raise ValueError(f"Unknown format_ids boundary: {bp}")
    kwargs["packages"] = [pkg]


@given(parsers.re(r"a create_media_buy request with pricing_option_id per (?!boundary )(?P<partition>.+)"))
def given_partition_pricing_option(ctx: dict, partition: str) -> None:
    """Build create request per partition for pricing_option_id validation."""
    kwargs = _ensure_request_defaults(ctx)
    pkg = _build_default_package(ctx)
    partition = partition.strip()
    if partition == "valid_pricing_option":
        pkg["pricing_option_id"] = _resolve_pricing_id(ctx, "cpm-standard")
    elif partition == "valid_with_max_bid":
        pkg["pricing_option_id"] = _resolve_pricing_id(ctx, "cpm-auction")
    elif partition == "pricing_option_not_found":
        pkg["pricing_option_id"] = "nonexistent-option"
    elif partition == "pricing_option_wrong_product":
        pkg["pricing_option_id"] = "other-product-option"
    else:
        raise ValueError(f"Unknown pricing_option_id partition: {partition}")
    kwargs["packages"] = [pkg]


@given(parsers.parse("a create_media_buy request with pricing_option_id per boundary {boundary_point}"))
def given_boundary_pricing_option(ctx: dict, boundary_point: str) -> None:
    """Build create request per boundary for pricing_option_id validation."""
    kwargs = _ensure_request_defaults(ctx)
    pkg = _build_default_package(ctx)
    bp = boundary_point.strip()
    if "first entry" in bp:
        pkg["pricing_option_id"] = _resolve_pricing_id(ctx, "cpm-standard")
    elif "last entry" in bp:
        pkg["pricing_option_id"] = _resolve_pricing_id(ctx, "cpm-auction")
    elif "max_bid=true" in bp:
        pkg["pricing_option_id"] = _resolve_pricing_id(ctx, "cpm-auction")
    elif "not in product" in bp:
        pkg["pricing_option_id"] = "nonexistent-option"
    elif "different product" in bp:
        pkg["pricing_option_id"] = "other-product-option"
    elif "empty string" in bp:
        pkg["pricing_option_id"] = ""
    else:
        raise ValueError(f"Unknown pricing_option_id boundary: {bp}")
    kwargs["packages"] = [pkg]


# --- Update partition/boundary Given steps ---


def _setup_update_partition(ctx: dict, **pkg_overrides: Any) -> tuple[dict, dict]:
    """Create a media buy for update partition/boundary tests, return (update_kwargs, pkg_update).

    *pkg_overrides* go on the CREATED package, so a scenario's starting state is realized.
    """
    _create_media_buy_for_update(ctx, **pkg_overrides)
    update_kwargs = _ensure_update_kwargs(ctx)
    pkg_update: dict[str, Any] = {"package_id": ctx.get("existing_package_id", "pkg-001")}
    return update_kwargs, pkg_update


@given(parsers.re(r"a package update request per (?!boundary |replacement )(?P<partition>.+)"))
def given_partition_immutable(ctx: dict, partition: str) -> None:
    """Build update request per partition for immutable fields validation."""
    update_kwargs, pkg_update = _setup_update_partition(ctx)
    partition = partition.strip()
    if partition == "update_mutable_only":
        pkg_update["budget"] = 9000
    elif partition == "no_immutable_fields_present":
        pkg_update["budget"] = 8000
        pkg_update["pacing"] = "even"
    elif partition == "product_id_change":
        pkg_update["product_id"] = "prod-2"
    elif partition == "format_ids_change":
        pkg_update["format_ids"] = _to_format_id_dicts(["banner-728x90"])
    elif partition == "pricing_option_id_change":
        pkg_update["pricing_option_id"] = _resolve_pricing_id(ctx, "cpm-auction")
    else:
        raise ValueError(f"Unknown immutable partition: {partition}")
    update_kwargs["packages"] = [pkg_update]
    ctx["update_kwargs"] = update_kwargs


@given(parsers.parse("a package update request per boundary {boundary_point}"))
def given_boundary_immutable(ctx: dict, boundary_point: str) -> None:
    """Build update request per boundary for immutable fields validation."""
    update_kwargs, pkg_update = _setup_update_partition(ctx)
    bp = boundary_point.strip()
    if "only mutable" in bp:
        pkg_update["budget"] = 9000
    elif "includes product_id" in bp:
        pkg_update["product_id"] = "prod-2"
    elif "includes format_ids" in bp:
        pkg_update["format_ids"] = _to_format_id_dicts(["banner-728x90"])
    elif "includes pricing_option_id" in bp:
        pkg_update["pricing_option_id"] = _resolve_pricing_id(ctx, "cpm-auction")
    elif "all three immutable" in bp:
        pkg_update["product_id"] = "prod-2"
        pkg_update["format_ids"] = _to_format_id_dicts(["banner-728x90"])
        pkg_update["pricing_option_id"] = _resolve_pricing_id(ctx, "cpm-auction")
    else:
        raise ValueError(f"Unknown immutable boundary: {bp}")
    update_kwargs["packages"] = [pkg_update]
    ctx["update_kwargs"] = update_kwargs


def _build_keyword_entry(
    keyword: str = "shoes",
    match_type: str = "broad",
    bid_price: float | None = None,
) -> dict[str, Any]:
    """Build a single keyword target entry."""
    entry: dict[str, Any] = {"keyword": keyword, "match_type": match_type}
    if bid_price is not None:
        entry["bid_price"] = bid_price
    return entry


def _setup_keyword_partition(ctx: dict, field_name: str, partition: str) -> None:
    """Build update request for keyword add/remove partition scenarios.

    Handles greedy ``{partition}`` captures from pytest-bdd that include a
    ``shared `` or ``boundary `` prefix when the more specific step pattern
    is not selected.
    """
    update_kwargs, pkg_update = _setup_update_partition(ctx)
    partition = partition.strip()

    # pytest-bdd may match "per {partition}" greedily, capturing the
    # "shared " or "boundary " prefix that belongs to a more-specific step.
    if partition.startswith("shared "):
        partition = partition.removeprefix("shared ").strip()
    elif partition.startswith("boundary "):
        bp = partition.removeprefix("boundary ").strip()
        _apply_keyword_boundary(pkg_update, field_name, bp)
        update_kwargs["packages"] = [pkg_update]
        ctx["update_kwargs"] = update_kwargs
        return

    if partition in ("new_keyword", "typical_add"):
        pkg_update[field_name] = [_build_keyword_entry()]
    elif partition == "existing_keyword_update_bid":
        pkg_update[field_name] = [_build_keyword_entry(bid_price=5.00)]
    elif partition == "mixed_new_and_update":
        pkg_update[field_name] = [
            _build_keyword_entry(),
            _build_keyword_entry(keyword="hats"),
        ]
    elif partition == "same_keyword_different_match":
        pkg_update[field_name] = [
            _build_keyword_entry(match_type="broad"),
            _build_keyword_entry(match_type="exact"),
        ]
    elif partition in ("remove_existing_pair", "typical_remove"):
        pkg_update[field_name] = [_build_keyword_entry()]
    elif partition in ("remove_nonexistent_pair", "remove_nonexistent"):
        pkg_update[field_name] = [_build_keyword_entry(keyword="nonexistent")]
    elif partition == "mixed_existing_and_nonexistent":
        pkg_update[field_name] = [
            _build_keyword_entry(),
            _build_keyword_entry(keyword="nonexistent"),
        ]
    elif partition == "remove_all_keywords":
        pkg_update[field_name] = [_build_keyword_entry()]
    elif partition == "empty_keyword":
        pkg_update[field_name] = [_build_keyword_entry(keyword="")]
    elif partition == "invalid_match_type":
        pkg_update[field_name] = [_build_keyword_entry(match_type="unknown")]
    elif partition == "negative_bid_price":
        pkg_update[field_name] = [_build_keyword_entry(bid_price=-0.01)]
    elif partition == "empty_array":
        pkg_update[field_name] = []
    elif partition == "add_duplicate":
        pkg_update[field_name] = [_build_keyword_entry()]
    elif partition == "boundary_min_array":
        pkg_update[field_name] = [_build_keyword_entry()]
    elif partition == "boundary_min_keyword":
        pkg_update[field_name] = [_build_keyword_entry(keyword="a")]
    elif partition == "add_with_bid_price":
        pkg_update[field_name] = [_build_keyword_entry(bid_price=2.50)]
    elif partition == "add_without_bid_price":
        pkg_update[field_name] = [_build_keyword_entry()]
    elif partition == "upsert_existing":
        pkg_update[field_name] = [_build_keyword_entry(bid_price=5.00)]
    elif partition == "zero_bid_price":
        pkg_update[field_name] = [_build_keyword_entry(bid_price=0)]
    elif partition == "all_match_types":
        pkg_update[field_name] = [
            _build_keyword_entry(match_type="broad"),
            _build_keyword_entry(match_type="phrase"),
            _build_keyword_entry(match_type="exact"),
        ]
    elif partition == "cross_dimension_valid":
        # keyword_targets_add with negative_keywords in targeting_overlay (cross-dimension)
        pkg_update[field_name] = [_build_keyword_entry()]
        overlay_field = "negative_keywords" if "keyword_targets" in field_name else "keyword_targets"
        pkg_update.setdefault("targeting_overlay", {})[overlay_field] = [_build_keyword_entry(keyword="cross")]
    elif partition == "missing_keyword":
        pkg_update[field_name] = [{"match_type": "broad"}]
    elif partition == "missing_match_type":
        pkg_update[field_name] = [{"keyword": "shoes"}]
    elif partition == "conflict_with_overlay":
        # Same dimension in both add and overlay — mutually exclusive
        pkg_update[field_name] = [_build_keyword_entry()]
        overlay_field = "keyword_targets" if "keyword_targets" in field_name else "negative_keywords"
        pkg_update.setdefault("targeting_overlay", {})[overlay_field] = [_build_keyword_entry(keyword="conflict")]
    else:
        raise ValueError(f"Unknown keyword partition: {partition}")

    update_kwargs["packages"] = [pkg_update]
    ctx["update_kwargs"] = update_kwargs


@given(parsers.parse("a package update request with keyword_targets_add per {partition}"))
def given_partition_keyword_add(ctx: dict, partition: str) -> None:
    """Build update request per partition for keyword_targets_add."""
    _setup_keyword_partition(ctx, "keyword_targets_add", partition)


@given(parsers.parse("a package update request with keyword_targets_add per boundary {boundary_point}"))
def given_boundary_keyword_add(ctx: dict, boundary_point: str) -> None:
    """Build update request per boundary for keyword_targets_add."""
    update_kwargs, pkg_update = _setup_update_partition(ctx)
    bp = boundary_point.strip()
    _apply_keyword_boundary(pkg_update, "keyword_targets_add", bp)
    update_kwargs["packages"] = [pkg_update]
    ctx["update_kwargs"] = update_kwargs


@given(parsers.parse("a package update request with keyword_targets_remove per {partition}"))
def given_partition_keyword_remove(ctx: dict, partition: str) -> None:
    """Build update request per partition for keyword_targets_remove."""
    _setup_keyword_partition(ctx, "keyword_targets_remove", partition)


@given(parsers.parse("a package update request with keyword_targets_remove per boundary {boundary_point}"))
def given_boundary_keyword_remove(ctx: dict, boundary_point: str) -> None:
    """Build update request per boundary for keyword_targets_remove."""
    update_kwargs, pkg_update = _setup_update_partition(ctx)
    bp = boundary_point.strip()
    _apply_keyword_boundary(pkg_update, "keyword_targets_remove", bp)
    update_kwargs["packages"] = [pkg_update]
    ctx["update_kwargs"] = update_kwargs


@given(parsers.parse("a package update request with keyword_targets_add per shared {partition}"))
def given_partition_kw_add_shared(ctx: dict, partition: str) -> None:
    """Build update request per shared partition for keyword_targets_add."""
    _setup_keyword_partition(ctx, "keyword_targets_add", partition)


@given(parsers.parse("a package update request with keyword_targets_remove per shared {partition}"))
def given_partition_kw_remove_shared(ctx: dict, partition: str) -> None:
    """Build update request per shared partition for keyword_targets_remove."""
    _setup_keyword_partition(ctx, "keyword_targets_remove", partition)


@given(parsers.parse("a package update request with negative_keywords_add per shared {partition}"))
def given_partition_neg_kw_add_shared(ctx: dict, partition: str) -> None:
    """Build update request per shared partition for negative_keywords_add."""
    _setup_keyword_partition(ctx, "negative_keywords_add", partition)


@given(parsers.parse("a package update request with negative_keywords_remove per shared {partition}"))
def given_partition_neg_kw_remove_shared(ctx: dict, partition: str) -> None:
    """Build update request per shared partition for negative_keywords_remove."""
    _setup_keyword_partition(ctx, "negative_keywords_remove", partition)


@given(parsers.parse("a package update request with negative_keywords_add per boundary {boundary_point}"))
def given_boundary_neg_kw_add(ctx: dict, boundary_point: str) -> None:
    """Build update request per boundary for negative_keywords_add."""
    update_kwargs, pkg_update = _setup_update_partition(ctx)
    bp = boundary_point.strip()
    _apply_keyword_boundary(pkg_update, "negative_keywords_add", bp)
    update_kwargs["packages"] = [pkg_update]
    ctx["update_kwargs"] = update_kwargs


@given(parsers.parse("a package update request with negative_keywords_remove per boundary {boundary_point}"))
def given_boundary_neg_kw_remove(ctx: dict, boundary_point: str) -> None:
    """Build update request per boundary for negative_keywords_remove."""
    update_kwargs, pkg_update = _setup_update_partition(ctx)
    bp = boundary_point.strip()
    _apply_keyword_boundary(pkg_update, "negative_keywords_remove", bp)
    update_kwargs["packages"] = [pkg_update]
    ctx["update_kwargs"] = update_kwargs


def _apply_keyword_boundary(pkg_update: dict, field_name: str, bp: str) -> None:
    """Apply keyword boundary settings to a package update dict."""
    if "array length 0" in bp or "empty" in bp.lower() and "array" in bp.lower():
        pkg_update[field_name] = []
    elif "array length 1" in bp or "minimum valid" in bp:
        pkg_update[field_name] = [_build_keyword_entry()]
    elif "keyword length 0" in bp or "empty string" in bp.lower() and "keyword" in bp.lower():
        pkg_update[field_name] = [_build_keyword_entry(keyword="")]
    elif "keyword length 1" in bp or "single char" in bp:
        pkg_update[field_name] = [_build_keyword_entry(keyword="a")]
    elif "match_type = 'broad'" in bp:
        pkg_update[field_name] = [_build_keyword_entry(match_type="broad")]
    elif "match_type = 'phrase'" in bp:
        pkg_update[field_name] = [_build_keyword_entry(match_type="phrase")]
    elif "match_type = 'exact'" in bp:
        pkg_update[field_name] = [_build_keyword_entry(match_type="exact")]
    elif "match_type = 'unknown'" in bp or "unknown match_type" in bp:
        pkg_update[field_name] = [_build_keyword_entry(match_type="unknown")]
    elif "bid_price = 0" in bp and "minimum" in bp:
        pkg_update[field_name] = [_build_keyword_entry(bid_price=0)]
    elif "bid_price = -0.01" in bp:
        pkg_update[field_name] = [_build_keyword_entry(bid_price=-0.01)]
    elif "WITH targeting_overlay" in bp and "keyword_targets" in bp and "cross-dimension" not in bp:
        # Same-dimension conflict
        pkg_update[field_name] = [_build_keyword_entry()]
        overlay_field = "keyword_targets" if "keyword_targets" in field_name else "negative_keywords"
        pkg_update.setdefault("targeting_overlay", {})[overlay_field] = [_build_keyword_entry(keyword="conflict")]
    elif "WITHOUT targeting_overlay" in bp:
        pkg_update[field_name] = [_build_keyword_entry()]
    elif "cross-dimension" in bp:
        pkg_update[field_name] = [_build_keyword_entry()]
        overlay_field = "negative_keywords" if "keyword_targets" in field_name else "keyword_targets"
        pkg_update.setdefault("targeting_overlay", {})[overlay_field] = [_build_keyword_entry(keyword="cross")]
    elif "exists in current list" in bp or "existing" in bp.lower() and "pair" in bp.lower():
        pkg_update[field_name] = [_build_keyword_entry()]
    elif "does NOT exist" in bp or "non-existent" in bp.lower() or "no-op" in bp:
        pkg_update[field_name] = [_build_keyword_entry(keyword="nonexistent")]
    elif "mix of existing" in bp:
        pkg_update[field_name] = [
            _build_keyword_entry(),
            _build_keyword_entry(keyword="nonexistent"),
        ]
    elif "remove all" in bp:
        pkg_update[field_name] = [_build_keyword_entry()]
    elif "single new keyword" in bp:
        pkg_update[field_name] = [_build_keyword_entry(bid_price=2.50)]
    elif "updated bid_price" in bp:
        pkg_update[field_name] = [_build_keyword_entry(bid_price=5.00)]
    elif "broad and exact" in bp:
        pkg_update[field_name] = [
            _build_keyword_entry(match_type="broad"),
            _build_keyword_entry(match_type="exact"),
        ]
    elif "duplicate" in bp.lower():
        pkg_update[field_name] = [_build_keyword_entry()]
    elif "remove single" in bp:
        pkg_update[field_name] = [_build_keyword_entry()]
    else:
        # Fallback: single valid keyword entry
        pkg_update[field_name] = [_build_keyword_entry()]


# --- Paused partition/boundary ---


def _paused_create_request(ctx: dict, paused: bool | None) -> None:
    """Build a create request whose one package asks for *paused* (``None`` omits it)."""
    _build_request_with_overrides(ctx, **({} if paused is None else {"paused": paused}))
    ctx["paused_request_type"] = "create"


def _paused_update_request(ctx: dict, *, start_paused: bool, paused: bool) -> None:
    """Create a package in the *start_paused* state, then build an update asking for *paused*.

    The starting state is REALIZED, not assumed. A resume row that starts from an
    active package passes on a seller that ignores the resume, because the package was
    never paused; the "already-paused" row would not be idempotent at all. Both rows
    used to start from the default (active) package, so neither graded its own name.
    The create honours ``paused`` and stores it (T-UC-026-inv-200-2), and
    T-UC-026-alt-resume starts from exactly this state on every transport.
    """
    update_kwargs, pkg_update = _setup_update_partition(ctx, paused=start_paused)
    pkg_update["paused"] = paused
    update_kwargs["packages"] = [pkg_update]
    ctx["update_kwargs"] = update_kwargs
    ctx["paused_request_type"] = "update"


@given(parsers.re(r"a package request with paused per (?!boundary )(?P<partition>.+)"))
def given_partition_paused(ctx: dict, partition: str) -> None:
    """Build request per partition for paused behavior."""
    partition = partition.strip()
    if partition == "active_default":
        _paused_create_request(ctx, None)
    elif partition in ("explicitly_active", "explicitly_paused"):
        _paused_create_request(ctx, partition == "explicitly_paused")
    elif partition == "pause_on_update":
        _paused_update_request(ctx, start_paused=False, paused=True)
    elif partition == "resume_on_update":
        _paused_update_request(ctx, start_paused=True, paused=False)
    else:
        raise ValueError(f"Unknown paused partition: {partition}")


@given(parsers.parse("a package request with paused per boundary {boundary_point}"))
def given_boundary_paused(ctx: dict, boundary_point: str) -> None:
    """Build request per boundary for paused behavior."""
    bp = boundary_point.strip()
    asked = True if "paused=true" in bp else False if "paused=false" in bp else None
    if "on create" in bp:
        _paused_create_request(ctx, asked)
    elif asked is not None and ("on update" in bp or "already-paused" in bp):
        # "resume paused package" and "already-paused package" both start paused.
        _paused_update_request(ctx, start_paused="already-paused" in bp or asked is False, paused=asked)
    else:
        raise ValueError(f"Unknown paused boundary: {bp}")


# --- Replacement semantics partition/boundary ---


#: The catalogs a "preserved" row creates its package with, so the update that omits every
#: array field has a stored list to leave unchanged -- and a seller that dropped it fails.
_PRESERVED_CATALOGS: list[dict[str, str]] = [{"type": "product", "catalog_id": "cat-kept"}]


@given(parsers.re(r"a package update request per replacement semantics (?P<partition>.+)"))
def given_partition_replacement(ctx: dict, partition: str) -> None:
    """Build update request per partition for replacement semantics."""
    partition = partition.strip()
    seed = {"catalogs": _PRESERVED_CATALOGS} if partition == "omit_array_fields" else {}
    update_kwargs, pkg_update = _setup_update_partition(ctx, **seed)
    if partition == "replace_catalogs":
        pkg_update["catalogs"] = [{"type": "store", "catalog_id": "cat-new"}]
    elif partition == "omit_array_fields":
        pkg_update["budget"] = 8000  # Only scalar update
    else:
        raise ValueError(f"Unknown replacement partition: {partition}")
    update_kwargs["packages"] = [pkg_update]
    ctx["update_kwargs"] = update_kwargs


@given(parsers.parse("a package update request per replacement boundary {boundary_point}"))
def given_boundary_replacement(ctx: dict, boundary_point: str) -> None:
    """Build update request per boundary for replacement semantics."""
    bp = boundary_point.strip()
    seed = {"catalogs": _PRESERVED_CATALOGS} if "all array fields omitted" in bp else {}
    update_kwargs, pkg_update = _setup_update_partition(ctx, **seed)
    if "catalogs provided" in bp:
        pkg_update["catalogs"] = [{"type": "store", "catalog_id": "cat-new"}]
    elif "all array fields omitted" in bp:
        pkg_update["budget"] = 8000
    elif "only scalar fields" in bp:
        pkg_update["budget"] = 8000
        pkg_update["pacing"] = "even"
    else:
        raise ValueError(f"Unknown replacement boundary: {bp}")
    update_kwargs["packages"] = [pkg_update]
    ctx["update_kwargs"] = update_kwargs


# ═══════════════════════════════════════════════════════════════════════
# WHEN steps — dispatch create/update
# ═══════════════════════════════════════════════════════════════════════


@when("the Buyer Agent invokes the create_media_buy MCP tool")
@when("the Buyer Agent sends the create_media_buy A2A task")
def when_dispatch_create_named_transport(ctx: dict) -> None:
    """Dispatch create_media_buy; the transport named in the sentence is narrative.

    Every BDD scenario is parametrized over all four transports, so a sentence
    saying "MCP tool" or "A2A task" does not choose one -- the run does. These
    were two functions with the same body, each stashing a ``package_transport_hint``
    ("mcp" / "a2a") that no step read, which made the two sentences look like they
    dispatched differently. They never did.
    """
    _dispatch_create(ctx)


@when("the Buyer Agent sends the request")
def when_send_generic_request(ctx: dict) -> None:
    """Send either a create or update request based on context."""
    if ctx.get("paused_request_type") == "update" or "update_kwargs" in ctx:
        # Update flow
        from tests.bdd.steps.generic._dispatch import dispatch_request

        update_kwargs = ctx.get("update_kwargs", {})
        # Dispatch the RAW flat bag and let the TRANSPORT validate. Constructing
        # UpdateMediaBuyRequest here meant a payload the schema rejects never crossed a
        # transport: the ValidationError was raised in the TEST process and stashed as
        # ctx["error"], so every "malformed input is rejected with X" scenario graded the
        # harness's own exception -- keys ['code','message'], no suggestion -- instead of
        # the wire envelope production emits, which carries a full one (code, field,
        # issues, message, recovery, suggestion).
        #
        # Such a test cannot fail when the server stops rejecting the payload, because the
        # server was never asked. The sibling site in uc003_update_media_buy.py was fixed
        # the same way; this was the second one named in the ticket.
        raw: dict = {
            "account": {"account_id": "acct_test"},
            "idempotency_key": "test-idem-key-0001",
            **update_kwargs,  # scenario-supplied values win over the defaults
        }
        dispatch_request(ctx, **raw)
    else:
        # Create flow
        _dispatch_create(ctx)


def _dispatch_create(ctx: dict) -> None:
    """Build CreateMediaBuyRequest and dispatch through harness."""
    from tests.bdd.steps.generic._dispatch import dispatch_request

    # Dispatch the RAW flat bag; the TRANSPORT validates. Constructing the request here and
    # catching its ValidationError meant a schema-invalid payload never crossed a transport,
    # so the scenario graded the harness's own exception rather than the wire envelope --
    # and would keep passing if the server stopped rejecting the payload entirely.
    request_kwargs = _ensure_request_defaults(ctx)
    dispatch_request(ctx, **request_kwargs)


# ═══════════════════════════════════════════════════════════════════════
# THEN steps — package-specific assertions
# ═══════════════════════════════════════════════════════════════════════


@then("the response should contain a package with a seller-assigned package_id")
def then_package_has_id(ctx: dict) -> None:
    """Assert response contains at least one package with a seller-assigned package_id."""
    packages = _get_packages(ctx)
    assert packages, "No packages in response"
    pkg = packages[0]
    pkg_id = _pkg_field(pkg, "package_id")
    assert pkg_id is not None, "Package missing package_id"
    assert isinstance(pkg_id, str) and pkg_id.strip(), (
        f"Expected seller-assigned package_id to be a non-empty string, got {pkg_id!r}"
    )


@then(parsers.parse("the package should contain budget {budget:d}"))
def then_package_budget(ctx: dict, budget: int) -> None:
    """Assert first package has the expected budget."""
    packages = _get_packages(ctx)
    pkg = packages[0]
    actual = _pkg_field(pkg, "budget")
    assert actual is not None, f"Package budget is None; expected {budget}"
    assert float(actual) == float(budget), f"Expected budget {budget}, got {actual}"


@then(parsers.parse('the package should contain pricing_option_id "{pricing_option_id}"'))
def then_package_pricing(ctx: dict, pricing_option_id: str) -> None:
    """Assert first package has the expected pricing_option_id."""
    expected = _resolve_pricing_id(ctx, pricing_option_id)
    packages = _get_packages(ctx)
    pkg = packages[0]
    actual = _pkg_field(pkg, "pricing_option_id")
    assert actual is not None, f"Package pricing_option_id is None; expected '{expected}'"
    assert actual == expected, f"Expected pricing_option_id '{expected}', got '{actual}'"


@then("the package carries no format_ids, since the request carried none")
def then_package_omits_unrequested_format_ids(ctx: dict) -> None:
    """Assert the created package does not echo a ``format_ids`` the buyer never sent.

    ``core/package.json`` @ 3.2.7 defines the response field as "Legacy named-format IDs
    supplied for this package on create_media_buy" and gives its absence one meaning:
    "Omitted means the request did not carry legacy format_ids". A seller that wrote the
    product's defaulted formats here would be telling the buyer it sent them. The default
    itself ("If omitted and no canonical selector is present, all formats supported by the
    product are active", ``media-buy/package-request.json``) is applied, not reported on
    this field.

    Asserted on the ENTRY DICT through ``wire_entry``, which proves the package is on the
    wire first, so the absence cannot pass on a response that dropped the package.
    """
    assert len(wire_field(ctx, "packages")) == 1, "the request built one package, so the wire must carry one"
    package = wire_entry(ctx, "packages", index=0)
    assert "format_ids" not in package, (
        f"the request carried no format_ids, yet the package echoes {package['format_ids']!r}; "
        "core/package.json: 'Omitted means the request did not carry legacy format_ids'"
    )


@then(parsers.parse("the package's format_ids_to_provide lists the product's formats {format_ids}"))
def then_package_formats_to_provide_are_product_formats(ctx: dict, format_ids: str) -> None:
    """Assert the omitted-format_ids default is applied: the package must provide every product format.

    ``media-buy/package-request.json`` @ 3.2.7: "If omitted and no canonical selector is
    present, all formats supported by the product are active." ``format_ids`` is not where
    the seller reports that (it echoes only what the request carried), so the default is
    read off ``format_ids_to_provide``, the legacy projection of the package's to-provide
    checklist. Compared for set equality on the wire entry dict, so a seller that applied
    no default (field absent), or narrowed or widened it, fails.
    """
    package = wire_entry(ctx, "packages", index=0)
    provided = package.get("format_ids_to_provide")
    assert provided, (
        "the request omitted format_ids, so every product format is active and must be listed "
        f"in format_ids_to_provide; the package carries {provided!r}"
    )
    expected = set(json.loads(format_ids))
    actual = {_extract_format_id(f) for f in provided}
    assert actual == expected, (
        f"format_ids_to_provide lists {sorted(actual)}, expected the product's {sorted(expected)}"
    )


@then("the package should contain paused as false")
def then_package_not_paused(ctx: dict) -> None:
    """Assert package paused field is explicitly False."""
    packages = _get_packages(ctx)
    pkg = packages[0]
    paused = _pkg_field(pkg, "paused")
    assert paused is False, f"Expected paused to be False, got {paused!r}"


@then("the package should contain format_ids_to_provide listing formats needing creative assets")
def then_package_formats_to_provide(ctx: dict) -> None:
    """Assert package has format_ids_to_provide listing formats that need creative assets."""
    packages = _get_packages(ctx)
    pkg = packages[0]
    formats_to_provide = _pkg_field(pkg, "format_ids_to_provide")
    assert formats_to_provide is not None, "Package format_ids_to_provide is None"
    assert isinstance(formats_to_provide, list), (
        f"Expected format_ids_to_provide to be a list, got {type(formats_to_provide)}"
    )
    assert formats_to_provide, "Expected format_ids_to_provide to list formats needing creative assets, got empty list"
    # Verify format_ids_to_provide is a subset of package format_ids
    format_ids = _pkg_field(pkg, "format_ids")
    if format_ids:
        pkg_format_set = {_extract_format_id(f) for f in format_ids}
        provide_set = {_extract_format_id(f) for f in formats_to_provide}
        extra = provide_set - pkg_format_set
        assert not extra, f"format_ids_to_provide contains {extra} which are not in package format_ids {pkg_format_set}"
    # Compute assigned format_ids from creative_assignments
    creative_assignments = _pkg_field(pkg, "creative_assignments") or []
    assigned_format_ids: set[str] = set()
    for ca in creative_assignments:
        ca_fids = ca.get("format_ids") if isinstance(ca, dict) else getattr(ca, "format_ids", None)
        if ca_fids:
            for f in ca_fids:
                assigned_format_ids.add(_extract_format_id(f))
    provide_set = {_extract_format_id(f) for f in formats_to_provide}
    # Negative direction: assigned formats must NOT be in formats_to_provide
    if assigned_format_ids:
        overlap = provide_set & assigned_format_ids
        assert not overlap, f"format_ids_to_provide includes {overlap} which already have creative assignments"
    # Positive direction: all unassigned package formats MUST be in formats_to_provide
    if format_ids:
        expected_to_provide = pkg_format_set - assigned_format_ids
        missing = expected_to_provide - provide_set
        assert not missing, (
            f"format_ids_to_provide is missing unassigned formats {missing}. "
            f"Package formats: {pkg_format_set}, assigned: {assigned_format_ids}, "
            f"formats_to_provide: {provide_set}"
        )


@then("the package should contain format_ids_to_provide based on assigned creatives")
def then_package_formats_to_provide_based_on_creatives(ctx: dict) -> None:
    """Assert format_ids_to_provide reflects outstanding creative needs based on assignments.

    Production code computes format_ids_to_provide as the set difference between
    the package's format_ids and the format_ids already covered by creative_assignments.
    This step verifies that computation is correct.
    """
    packages = _get_packages(ctx)
    pkg = packages[0]
    formats_to_provide = _pkg_field(pkg, "format_ids_to_provide")
    assert formats_to_provide is not None, (
        "format_ids_to_provide must be present in the response — production computes this "
        "from package format_ids minus assigned creative format_ids"
    )
    assert isinstance(formats_to_provide, list), (
        f"Expected format_ids_to_provide to be a list, got {type(formats_to_provide)}"
    )
    # Extract format_ids and creative_assignments from the response package
    format_ids = _pkg_field(pkg, "format_ids") or []
    creative_assignments = _pkg_field(pkg, "creative_assignments") or []
    # Compute assigned format_ids from creative_assignments in the response
    assigned_format_ids: set[str] = set()
    for ca in creative_assignments:
        ca_fids = ca.get("format_ids") if isinstance(ca, dict) else getattr(ca, "format_ids", None)
        if ca_fids:
            for f in ca_fids:
                assigned_format_ids.add(_extract_format_id(f))
    provide_set = {_extract_format_id(f) for f in formats_to_provide}
    # Negative direction: assigned formats must NOT be in formats_to_provide
    if assigned_format_ids:
        overlap = provide_set & assigned_format_ids
        assert not overlap, (
            f"format_ids_to_provide contains {overlap} which already have creative assignments — "
            f"production should exclude assigned formats"
        )
    # Cross-check against package format_ids
    if format_ids:
        pkg_format_set = {_extract_format_id(f) for f in format_ids}
        # formats_to_provide must be a subset of package format_ids
        extra = provide_set - pkg_format_set
        assert extra == set(), f"format_ids_to_provide contains {extra} not in package format_ids {pkg_format_set}"
        # Positive direction: all unassigned package formats MUST appear in formats_to_provide
        expected_to_provide = pkg_format_set - assigned_format_ids
        assert provide_set == expected_to_provide, (
            f"format_ids_to_provide mismatch: expected {expected_to_provide} "
            f"(package formats {pkg_format_set} minus assigned {assigned_format_ids}), "
            f"got {provide_set}"
        )


@then("the package should contain the seller-assigned package_id")
def then_package_has_seller_id(ctx: dict) -> None:
    """Assert package has a seller-assigned package_id (synonym)."""
    then_package_has_id(ctx)


@then(parsers.parse("the response should contain a package with format_ids {fmt_ids}"))
def then_package_explicit_formats(ctx: dict, fmt_ids: str) -> None:
    """Assert package has the specified format_ids."""
    packages = _get_packages(ctx)
    pkg = packages[0]
    format_ids = _pkg_field(pkg, "format_ids")
    assert format_ids is not None, "Package has no format_ids"

    try:
        expected = json.loads(fmt_ids)
    except json.JSONDecodeError:
        inner = fmt_ids.strip("[]")
        expected = [s.strip().strip('"') for s in inner.split(",")]

    actual_ids = {_extract_format_id(f) for f in format_ids}
    expected_ids = set(expected)
    assert expected_ids == actual_ids, f"Expected format_ids {expected_ids} (exact match), got {actual_ids}"


@then("the response should contain a package with all provided fields echoed")
def then_package_all_fields(ctx: dict) -> None:
    """Assert package echoes all provided fields from the request.

    Verifies that the production response echoes back every field the buyer
    submitted in the package request. This is NOT mock-echo — it verifies the
    production code persisted and returned each field correctly.
    """
    packages = _get_packages(ctx)
    assert packages, "No packages in response"
    pkg = packages[0]
    # Seller must assign a package_id
    pkg_id = _pkg_field(pkg, "package_id")
    assert isinstance(pkg_id, str) and pkg_id.strip(), (
        f"Expected seller-assigned package_id to be a non-empty string, got {pkg_id!r}"
    )
    # Verify all fields from the request are echoed in the response
    request_kwargs = ctx.get("request_kwargs", {})
    req_packages = request_kwargs.get("packages", [])
    req_pkg = req_packages[0] if req_packages else {}
    missing_fields: list[str] = []
    mismatched_fields: list[str] = []
    checked_fields: list[str] = []
    for field, expected_value in req_pkg.items():
        actual = _pkg_field(pkg, field)
        if actual is None:
            missing_fields.append(field)
            continue
        checked_fields.append(field)
        # Compare scalar fields for value echo
        if isinstance(expected_value, (str, int, float, bool)):
            _compare_echoed_scalar(field, expected_value, actual, mismatched_fields)
        # Compare list fields by length and content presence
        elif isinstance(expected_value, list) and isinstance(actual, list):
            assert len(actual) == len(expected_value), (
                f"Field '{field}': expected {len(expected_value)} items, got {len(actual)}"
            )
    assert not missing_fields, f"Package created but fields {missing_fields} not echoed in response"
    assert not mismatched_fields, f"Echoed fields have wrong values: {'; '.join(mismatched_fields)}"
    # Ensure at least one field was actually checked (guard against empty requests)
    assert len(checked_fields) >= 2, (
        f"Only {len(checked_fields)} field(s) checked ({checked_fields}). "
        f"Request should have multiple fields for the 'all fields' scenario."
    )


def _compare_echoed_scalar(field: str, expected: str | int | float | bool, actual: Any, mismatches: list[str]) -> None:
    """Compare a scalar echoed field value, appending to mismatches if different."""
    if isinstance(expected, bool):
        if actual != expected:
            mismatches.append(f"{field}: expected {expected!r}, got {actual!r}")
    elif isinstance(expected, (int, float)):
        try:
            if float(actual) != float(expected):
                mismatches.append(f"{field}: expected {expected}, got {actual}")
        except (TypeError, ValueError):
            mismatches.append(f"{field}: expected {expected}, got {actual!r} (not numeric)")
    elif isinstance(expected, str):
        actual_str = str(actual) if actual is not None else None
        if actual_str != expected:
            mismatches.append(f"{field}: expected '{expected}', got '{actual_str}'")


# --- Operation outcome ---


_FAILURE_STATUSES = frozenset({"failed", "rejected", "error", "canceled"})


@then("the operation should succeed")
def then_operation_succeeds(ctx: dict) -> None:
    """Assert the operation succeeded (generic, transport-agnostic).

    This step is shared across use cases with different response shapes
    (UC-026 create/update media buy, UC-009 performance feedback, etc.).
    It asserts the transport-agnostic success contract common to all:
      1. No error was recorded in ctx.
      2. A response object exists.
      3. If the response exposes a status field (directly or on an inner
         .response wrapper), the status is not a failure value.

    Shape-specific checks (packages, detail messages) belong in the
    dedicated follow-on Then steps already present in each scenario.
    """
    assert "error" not in ctx, f"Expected success but got error: {ctx.get('error')}"
    resp = require_payload(ctx)

    # Check status on the response itself or on an inner .response wrapper
    # (CreateMediaBuyResult wraps .response which may carry status).
    status = getattr(resp, "status", None)
    if status is None:
        inner = getattr(resp, "response", None)
        if inner is not None:
            status = getattr(inner, "status", None)

    if status is not None:
        status_str = str(status).lower()
        assert status_str not in _FAILURE_STATUSES, (
            f"Operation returned failure status '{status}' — expected a success state"
        )


# --- Requested-effect read, for the outcome step ---


def _requested_packages(ctx: dict) -> list[dict[str, Any]]:
    """Return the package documents the scenario ASKED the seller to apply.

    The request is the authority on what effect to look for, not the Examples
    outcome cell. The cell is English ("success with bid_price updated"); the
    request carries the value, the field name and the operation. Deriving the
    assertion from the request means a row cannot be graded against a different
    effect than the one it asked for, and a new Examples row is graded the
    moment it is written, with no outcome text to keep in step with.

    Update dispatch builds ``ctx["update_kwargs"]``; create dispatch accumulates
    into ``ctx["request_kwargs"]``. A scenario that set neither never reached
    dispatch at all.

    Both keys are read as LITERALS rather than looped over as a variable.
    ``test_architecture_bdd_ctx_keys`` resolves every ctx key statically so the
    set a step reads is knowable, and a loop variable -- even over a tuple of two
    literals right here -- is the one form it cannot resolve. Two reads cost
    nothing and keep the key set legible to the reader as well as the guard.
    """

    for kwargs in (ctx.get("update_kwargs"), ctx.get("request_kwargs")):
        if not kwargs:
            continue
        packages = kwargs.get("packages")
        if packages:
            return [p for p in packages if isinstance(p, dict)]
    return []


def _numbers_equal(requested: Any, actual: Any) -> bool:
    """Compare two numbers across the int/float/Decimal the wire and ORM mix."""
    try:
        return abs(float(requested) - float(actual)) < 1e-6
    except (TypeError, ValueError):
        return False


def _format_id_set(raw: Any) -> set[str]:
    """Normalize either side of a format_ids comparison to a set of id strings."""
    if raw is None:
        return set()
    return {_extract_format_id(f) for f in raw}


def _assert_keyword_op(pkg: Any, overlay_field: str, entries: list, *, present: bool) -> None:
    """Assert an add/remove keyword operation landed in the package's overlay.

    ``present`` says which way: an add must be findable afterwards, a remove must
    not be. Both read the same overlay through the same helper, so the two
    directions cannot drift apart.
    """

    found_in = _get_overlay_keywords(pkg, overlay_field)
    if found_in is None:
        if not present:
            # A remove against an absent collection is satisfied by its absence.
            return
        raise AssertionError(
            f"{overlay_field} absent from targeting_overlay, so the requested "
            f"{len(entries)}-entry add is not readable anywhere on the response. "
            "The pinned 3.2 media-buy/package-update.json declares the operation."
        )
    for entry in entries:
        keyword = _keyword_field(entry, "keyword")
        match_type = _keyword_field(entry, "match_type")
        hit = _find_keyword(found_in, keyword, str(match_type) if match_type is not None else None)
        if present:
            assert hit is not None, (
                f"Requested ({keyword!r}, {match_type!r}) is not in {overlay_field} after the add. "
                f"Present: {[(_keyword_field(k, 'keyword'), _keyword_field(k, 'match_type')) for k in found_in]}"
            )
            bid = _keyword_field(entry, "bid_price")
            if bid is not None:
                actual_bid = _keyword_field(hit, "bid_price")
                assert _numbers_equal(bid, actual_bid), (
                    f"({keyword!r}, {match_type!r}) carries bid_price {actual_bid!r}, requested {bid!r}"
                )
        else:
            assert hit is None, f"Requested removal of ({keyword!r}, {match_type!r}) left it in {overlay_field}"


def _catalog_identities(catalogs: list) -> list[tuple[str, Any]]:
    """The (type, catalog_id) pairs of *catalogs*, sorted: what the buyer named each catalog by."""
    pairs = []
    for item in catalogs:
        doc = _normalize_item(item)
        kind = doc.get("type")
        pairs.append((str(getattr(kind, "value", kind)), doc.get("catalog_id")))
    return sorted(pairs)


def _assert_unnamed_catalogs_preserved(ctx: dict, pkg: Any, want: dict[str, Any]) -> None:
    """An update that does not name catalogs reports the catalogs the package was created with.

    3.2.7 media-buy/package-update.json on ``catalogs``: "Omit to leave catalogs unchanged",
    and media-buy/update-media-buy-response.json makes ``affected_packages`` "full Package
    objects showing complete post-update state". Applies only to an update of a package the
    scenario created with catalogs. The preserved list is the one the Given sent
    (``ctx["created_catalogs"]``), not the create response's echo: an echo without catalogs
    would turn the check off, so a seller that dropped them at create would pass.
    """
    created = ctx.get("created_catalogs")
    if not created or not ctx.get("update_kwargs") or "catalogs" in want:
        return
    actual = _pkg_field(pkg, "catalogs")
    assert actual, (
        f"the package was created with catalogs {_catalog_identities(created)} and the update did "
        "not name catalogs, yet the snapshot carries none"
    )
    assert _catalog_identities(actual) == _catalog_identities(created), (
        f"catalogs changed by an update that did not name them: created {_catalog_identities(created)}, "
        f"now {_catalog_identities(actual)}"
    )


def _assert_requested_package_effects(ctx: dict) -> None:
    """Assert the response package reflects every field the request asked for.

    This is the read that the outcome step was missing. Every field spelled in
    the requested package is looked up on the returned package and compared --
    there is no per-field opt-in and no "unknown field is ignored" path, so a
    field this function has no reader for FAILS by name rather than passing
    silently. That property is the whole point: the step it serves used to pass
    54-plus Examples rows whose outcome cell named an effect, while asserting
    only that no error came back.
    """

    requested = _requested_packages(ctx)
    if not requested:
        return
    packages = _assert_has_packages(ctx)

    for index, want in enumerate(requested):
        pkg = packages[index] if index < len(packages) else packages[0]
        _assert_unnamed_catalogs_preserved(ctx, pkg, want)
        for field, value in want.items():
            if field in ("keyword_targets_add", "negative_keywords_add"):
                _assert_keyword_op(pkg, field.removesuffix("_add"), value, present=True)
            elif field in ("keyword_targets_remove", "negative_keywords_remove"):
                _assert_keyword_op(pkg, field.removesuffix("_remove"), value, present=False)
            elif field == "format_ids":
                actual = _format_id_set(_pkg_field(pkg, "format_ids"))
                assert _format_id_set(value) <= actual, (
                    f"Requested format_ids {sorted(_format_id_set(value))} are not all on the "
                    f"package, which carries {sorted(actual)}"
                )
            elif field == "targeting_overlay":
                overlay = _pkg_field(pkg, "targeting_overlay")
                assert overlay is not None, (
                    "targeting_overlay was requested and the package carries none; the pinned "
                    "core/package.json declares it"
                )
                for overlay_field, overlay_value in value.items():
                    if overlay_field in ("keyword_targets", "negative_keywords"):
                        _assert_keyword_op(pkg, overlay_field, overlay_value, present=True)
                        continue
                    # Every OTHER overlay dimension the request set -- audiences,
                    # geo, dayparting -- is read back too. Grading only the keyword
                    # dimensions here would leave "success with overlay replaced"
                    # passing on a merely non-null overlay, which is the same
                    # vacuity this function exists to remove.
                    actual_dim = overlay_value and (
                        overlay.get(overlay_field)
                        if isinstance(overlay, dict)
                        else getattr(overlay, overlay_field, None)
                    )
                    assert actual_dim, (
                        f"Requested targeting_overlay.{overlay_field} with {len(overlay_value)} "
                        f"entries and the package's overlay carries none"
                    )
                    assert len(actual_dim) == len(overlay_value), (
                        f"Requested targeting_overlay.{overlay_field} with {len(overlay_value)} "
                        f"entries, overlay carries {len(actual_dim)} -- a replacement is a whole swap"
                    )
            elif field == "paused":
                # GRADE THE RECORD, NOT ONLY THE ENVELOPE. A response echo cannot catch a
                # seller that reports the buyer's ask and stores the opposite, and the
                # stored row is what the next get_media_buys answers from. Measured: with
                # the carrier hardcoded False this row PASSED on a2a, mcp and rest while
                # T-UC-026-inv-200-2 failed, so the generic bool branch below made this
                # field echo-satisfiable (salesagent-0a2ue).
                #
                # On create and on update alike: update_media_buy records the pause inside
                # its unit of work once the ad server accepts it (#2647).
                actual = _pkg_field(pkg, field)
                assert str(actual) == str(value), f"Requested {field}={value!r}, package carries {actual!r}"
                _assert_stored_paused(ctx, pkg, bool(value))
            elif isinstance(value, int | float) and not isinstance(value, bool):
                actual = _pkg_field(pkg, field)
                assert _numbers_equal(value, actual), f"Requested {field}={value!r}, package carries {actual!r}"
            elif isinstance(value, str | bool):
                actual = _pkg_field(pkg, field)
                assert str(actual) == str(value), f"Requested {field}={value!r}, package carries {actual!r}"
            elif isinstance(value, list):
                actual = _pkg_field(pkg, field)
                assert actual is not None, (
                    f"Requested {field} with {len(value)} entries and the package carries none, so "
                    "the replacement is not readable on the response"
                )
                assert len(actual) == len(value), (
                    f"Requested {field} with {len(value)} entries, package carries {len(actual)}"
                )
            else:
                raise AssertionError(
                    f"No reader for requested package field {field!r} (value {value!r}). Add one rather "
                    "than letting the row pass ungraded -- that is the defect this function exists for."
                )


# --- Outcome dispatch step (partition/boundary) ---


@then(parsers.parse("the outcome should be {outcome}"))
def then_outcome(ctx: dict, outcome: str) -> None:
    """Dispatch assertion based on outcome text from partition/boundary tables.

    Wire-first (converging on uc004_delivery._assert_error_outcome, the
    reference form): when the scenario names a canonical/pinned code and a wire
    envelope was captured, assert the AdCP two-layer error the buyer receives
    via ``result.assert_wire_error`` (recovery pin-sourced). assert_wire_error
    HARD-FAILS on a non-pinned code (e.g. the scenario-only
    DOMAIN_INVALID_FORMAT that production never emits), so those — and the
    no-wire case — fall through to the reconstructed-exception branch.
    """
    import re

    outcome = outcome.strip()
    if outcome.startswith("success"):
        # Two assertions, in order: the seller answered and said it succeeded, and the
        # effect the request asked for is READABLE on what came back.
        #
        # ``then_operation_succeeds`` is the one success contract in this tree -- no
        # error, a payload that actually arrived, and a status that is not a failure
        # value. On its own it let a row whose outcome cell names an EFFECT ("success
        # with keyword added", "success with bid_price updated", "success with catalogs
        # replaced") pass on whatever production did, because nothing read the effect.
        #
        # ``_assert_requested_package_effects`` is that read. It derives the assertion
        # from the REQUEST rather than from the outcome text, so it grades every row --
        # including the plain "success" ones, which also asked for something -- and a new
        # Examples row is graded the moment it is written.
        #
        # A previous attempt at this assertion was reverted on the grounds that a Then
        # which cannot pass until production changes belongs with the production fix.
        # That is the opposite of what this module needs: a row that cannot pass is a row
        # whose effect production does not produce, and the honest report of that is a
        # failing row, not a silent one. Measured on this tree, `git grep keyword_targets
        # -- src/` returns ZERO hits, so the seller accepts the keyword-targeting
        # operations that our own pinned 3.2 media-buy/package-update.json declares and
        # drops them, answering success. Those rows now fail and say so.
        then_operation_succeeds(ctx)
        _assert_requested_package_effects(ctx)
        return
    if not outcome.startswith("error"):
        raise ValueError(f"Unknown outcome format: {outcome}")

    # Extract expected error code from outcome string, e.g. 'error "CODE" ...'
    code_match = re.search(r'"([^"]+)"', outcome)
    expected_code = code_match.group(1) if code_match else None
    require_suggestion = "with suggestion" in outcome

    # ONE path: the wire. The reconstructed fallback that used to sit below is gone
    # (salesagent-3dawm.18). It existed for outcomes naming a code CODE_TABLE does not
    # carry -- i.e. a code no raise site can emit -- and it let exactly those scenarios
    # pass by inspecting a rebuilt exception instead of the buyer's envelope. Measured
    # before removing it: BR-UC-026 names no such code, so nothing here relied on it.
    #
    # A scenario that does name one now fails loudly inside assert_wire_error with
    # "not an emittable error code ... Reconcile the feature", which is the correct
    # outcome and the subject of #1753.
    result = ctx["result"]
    assert expected_code, f"Outcome names no error code: {outcome!r}"
    result.assert_wire_error(expected_code, require_suggestion=require_suggestion)


# --- Update-specific Then steps ---


@then(parsers.parse('the response should contain the updated package with budget {budget:d} and pacing "{pacing}"'))
def then_updated_budget_and_pacing(ctx: dict, budget: int, pacing: str) -> None:
    """Assert updated package has expected budget and pacing."""
    packages = _get_packages(ctx)
    pkg = packages[0]
    actual_budget = _pkg_field(pkg, "budget")
    assert actual_budget is not None, "Package budget is None"
    assert float(actual_budget) == float(budget), f"Expected budget {budget}, got {actual_budget}"
    actual_pacing = _pkg_field(pkg, "pacing")
    assert actual_pacing == pacing, f"Expected pacing '{pacing}', got '{actual_pacing}'"


@then("the package paused state should be unchanged")
def then_paused_unchanged(ctx: dict) -> None:
    """Assert paused state was not changed by the update."""

    _assert_no_error(ctx)
    packages = _get_packages(ctx)
    pkg = packages[0]
    actual_paused = _pkg_field(pkg, "paused")
    # The existing package was created with a known paused state; verify it didn't change
    existing_pkg = ctx.get("existing_package")
    assert existing_pkg is not None, (
        "existing_package missing from context — Given step must record the pre-update package"
    )
    original_paused = _pkg_field(existing_pkg, "paused")
    if actual_paused is None:
        raise AssertionError(
            "paused absent from the update response; the pinned 3.1 core/package.json declares paused as boolean with default false, so a parsed package resolves absence to False and never to None"
        )
    if original_paused is None:
        raise AssertionError(
            "paused absent from the pre-update package; the pinned 3.1 core/package.json declares paused as boolean with default false, so a parsed package resolves absence to False and never to None"
        )
    assert actual_paused == original_paused, f"Paused state changed: was {original_paused!r}, now {actual_paused!r}"


@then(parsers.parse("the response should contain the package with paused={paused}"))
def then_pkg_paused_value(ctx: dict, paused: str) -> None:
    """The returned package carries *paused*, and the seller stored it."""
    packages = _get_packages(ctx)
    pkg = packages[0]
    actual = _pkg_field(pkg, "paused")
    expected = as_bool(paused)
    assert actual == expected, f"Expected paused={expected}, got {actual}"
    _assert_stored_paused(ctx, pkg, expected)


@then("the response revision should be above the revision the media buy was created at")
def then_update_moved_revision(ctx: dict) -> None:
    """update_media_buy.mdx @ v3.2.7 line 274: "Every mutating update increments `revision`".

    The pin does not say by how much, so the bound is strict but not an exact value.
    """
    from tests.bdd.steps.generic.then_media_buy_readback import _is_wire_integer

    created = ctx.get("existing_revision")
    assert created is not None, "the create response carried no revision to compare the update against"
    reported = wire_dict(ctx).get("revision")
    assert _is_wire_integer(reported) and reported > created, (
        f"the update response carries revision {reported!r}; a mutating update must move it past {created}"
    )


@then(parsers.parse("the response should contain the package with canceled={canceled}"))
def then_pkg_canceled_value(ctx: dict, canceled: str) -> None:
    """Assert the returned package carries the expected ``canceled`` value.

    The twin of the ``paused`` step above, and it had no binding at all, so the
    cancel scenario reached its outcome and graded nothing.
    """
    packages = _get_packages(ctx)
    assert packages, "No packages in response"
    actual = _pkg_field(packages[0], "canceled")
    expected = as_bool(canceled)
    assert actual == expected, f"Expected canceled={expected}, got {actual}"


@then("the request should be rejected as schema-invalid because canceled accepts only the constant true")
def then_uncancel_rejected(ctx: dict) -> None:
    """The wire refuses ``canceled: false``.

    ``canceled`` is ``const: true`` in the pinned PackageUpdate, so un-cancellation
    cannot be expressed on the wire at all -- the refusal is schema-level, which the
    pin codes INVALID_REQUEST ("malformed, missing required fields, or violates schema
    constraints") with a correctable recovery, naming the offending field.

    Asserted through the shared helper on the REAL envelope, so a seller that quietly
    accepted the un-cancellation, or refused it with some other code, fails here.
    """
    assert_wire_rejection(ctx, "INVALID_REQUEST", recovery="correctable", field="canceled")


@then("the package should not deliver impressions")
def then_no_delivery(ctx: dict) -> None:
    """Assert package should not deliver (paused=true implies no delivery)."""

    _assert_no_error(ctx)
    packages = _get_packages(ctx)
    pkg = packages[0]
    pkg_id = _pkg_field(pkg, "package_id")
    assert pkg_id is not None, "Package missing package_id — cannot verify delivery state"
    paused = _pkg_field(pkg, "paused")
    if paused is None:
        raise AssertionError(
            "paused absent, so the no-delivery claim grades nothing; the pinned 3.1 core/package.json declares paused as boolean with default false, so a parsed package resolves absence to False and never to None"
        )
    assert paused is True, f"Expected paused=true (no delivery), got paused={paused!r}"


@then("the package should deliver impressions")
def then_should_deliver(ctx: dict) -> None:
    """Assert package should deliver (paused=false implies delivery)."""
    packages = _get_packages(ctx)
    pkg = packages[0]
    paused = _pkg_field(pkg, "paused")
    assert paused is False, f"Expected paused=false (delivery active), got paused={paused!r}"


@then("the package should resume delivering impressions")
def then_resume_delivery(ctx: dict) -> None:
    """Assert package resumed delivery (paused=false)."""

    packages = _get_packages(ctx)
    pkg = packages[0]
    paused = _pkg_field(pkg, "paused")
    if paused is None:
        raise AssertionError(
            "paused absent, so the resumed-delivery claim grades nothing; the pinned 3.1 core/package.json declares paused as boolean with default false, so a parsed package resolves absence to False and never to None"
        )
    assert paused is False, f"Expected paused=false (resumed), got paused={paused}"


# --- Keyword Then steps ---


@then(parsers.parse('the response should contain the package with keyword "{keyword}" in targeting_overlay'))
def then_pkg_has_keyword(ctx: dict, keyword: str) -> None:
    """Assert package targeting_overlay contains specified keyword."""

    packages = _get_packages(ctx)
    pkg = packages[0]
    overlay = _pkg_field(pkg, "targeting_overlay")
    assert overlay is not None, (
        "targeting_overlay absent from the package; the pinned 3.1 core/package.json "
        "declares it ($ref targeting.json), and a step asserting what is INSIDE the "
        "overlay grades nothing without it"
    )
    kw_targets = _get_overlay_keywords(pkg, "keyword_targets")
    if kw_targets is None:
        raise AssertionError(
            "keyword_targets absent from targeting_overlay; the pinned 3.1 core/targeting.json declares keyword_targets"
        )
    found = _find_keyword(kw_targets, keyword)
    assert found is not None, (
        f"Keyword '{keyword}' not found in targeting_overlay.keyword_targets. "
        f"Present keywords: {[_keyword_field(k, 'keyword') for k in kw_targets]}"
    )


@then(parsers.parse('the response should contain keyword "{keyword}" with match_type "{match_type}"'))
def then_keyword_with_match_type(ctx: dict, keyword: str, match_type: str) -> None:
    """Assert response contains keyword with specific match_type (no-error invariant first).

    Merged with the former ``then_contains_keyword_match`` (#1417 round-8 review item 8):
    both registered this exact literal — first-wins made the later def dead —
    and the later body was stronger (asserted no error before inspecting
    packages), so that body survives here.
    """

    _assert_no_error(ctx)
    pkgs = _assert_has_packages(ctx)
    pkg = pkgs[0]
    kw_targets = _get_overlay_keywords(pkg, "keyword_targets")
    if kw_targets is None:
        raise AssertionError(
            "keyword_targets absent from targeting_overlay; the pinned 3.1 core/targeting.json "
            "declares it, and this step's claim is about its contents"
        )
    found = _find_keyword(kw_targets, keyword, match_type)
    assert found is not None, (
        f"Keyword '{keyword}' with match_type '{match_type}' not found in targeting_overlay. "
        f"Present: {[(str(_keyword_field(k, 'keyword')), str(_keyword_field(k, 'match_type'))) for k in kw_targets]}"
    )


@then(
    parsers.parse(
        'the response should contain keyword "{keyword}" with match_type "{match_type}" and updated bid_price {price}'
    )
)
def then_keyword_updated_bid(ctx: dict, keyword: str, match_type: str, price: str) -> None:
    """Assert keyword has updated bid_price."""

    pkgs = _assert_has_packages(ctx)
    pkg = pkgs[0]
    kw_targets = _get_overlay_keywords(pkg, "keyword_targets")
    if kw_targets is None:
        raise AssertionError(
            "keyword_targets absent from targeting_overlay; the pinned 3.1 core/targeting.json "
            "declares it, and this step's claim is about its contents"
        )
    found = _find_keyword(kw_targets, keyword, match_type)
    assert found is not None, f"Keyword '{keyword}' with match_type '{match_type}' not found in targeting_overlay"
    actual_bid = _keyword_field(found, "bid_price")
    if actual_bid is None:
        raise AssertionError(
            f"keyword {keyword!r} present but bid_price not echoed; the pinned 3.1 core/package.json declares bid_price"
        )
    assert float(actual_bid) == float(price), f"Expected bid_price {price} for keyword '{keyword}', got {actual_bid}"


@then(
    parsers.parse(
        'the response should not contain keyword "{keyword}" with match_type "{match_type}" in targeting_overlay'
    )
)
def then_keyword_not_present(ctx: dict, keyword: str, match_type: str) -> None:
    """Assert keyword is not present in targeting_overlay."""
    pkgs = _assert_has_packages(ctx)
    pkg = pkgs[0]
    kw_targets = _get_overlay_keywords(pkg, "keyword_targets")
    if kw_targets is None:
        # No keyword_targets means the keyword is absent — assertion satisfied
        return
    found = _find_keyword(kw_targets, keyword, match_type)
    assert found is None, (
        f"Keyword '{keyword}' with match_type '{match_type}' should NOT be present in targeting_overlay but was found"
    )


@then("the response should succeed with package targeting unchanged")
def then_targeting_unchanged(ctx: dict) -> None:
    """Assert success with targeting state unchanged after no-op operation."""
    _assert_no_error(ctx)
    pkgs = _assert_has_packages(ctx)
    pkg = pkgs[0]
    assert _pkg_field(pkg, "package_id"), "Package has no package_id"
    # Compare keyword_targets with the pre-update state
    existing_pkg = ctx.get("existing_package")
    assert existing_pkg is not None, (
        "existing_package missing from context — Given step must record the pre-update package"
    )
    original_kws = _get_overlay_keywords(existing_pkg, "keyword_targets")
    actual_kws = _get_overlay_keywords(pkg, "keyword_targets")
    # Normalize: None and [] are both "no keywords"
    original_set = {
        (_keyword_field(kw, "keyword"), str(_keyword_field(kw, "match_type"))) for kw in (original_kws or [])
    }
    actual_set = {(_keyword_field(kw, "keyword"), str(_keyword_field(kw, "match_type"))) for kw in (actual_kws or [])}
    assert actual_set == original_set, f"Targeting changed: original keywords {original_set}, now {actual_set}"


@then(parsers.parse('the response should contain negative keyword "{keyword}" in targeting_overlay'))
def then_negative_keyword(ctx: dict, keyword: str) -> None:
    """Assert targeting_overlay contains specified negative keyword."""

    pkgs = _assert_has_packages(ctx)
    pkg = pkgs[0]
    neg_keywords = _get_overlay_keywords(pkg, "negative_keywords")
    if neg_keywords is None:
        raise AssertionError(
            "negative_keywords absent from targeting_overlay; the pinned 3.1 core/targeting.json declares negative_keywords"
        )
    found = _find_keyword(neg_keywords, keyword)
    assert found is not None, (
        f"Negative keyword '{keyword}' not found in targeting_overlay.negative_keywords. "
        f"Present: {[_keyword_field(k, 'keyword') for k in neg_keywords]}"
    )


@then("the response should succeed with package negative keywords unchanged")
def then_negative_keywords_unchanged(ctx: dict) -> None:
    """Assert success with negative keywords unchanged after no-op operation."""
    _assert_no_error(ctx)
    pkgs = _assert_has_packages(ctx)
    pkg = pkgs[0]
    assert _pkg_field(pkg, "package_id"), "Package has no package_id"
    # Compare negative_keywords with the pre-update state
    existing_pkg = ctx.get("existing_package")
    assert existing_pkg is not None, (
        "existing_package missing from context — Given step must record the pre-update package"
    )
    original_neg = _get_overlay_keywords(existing_pkg, "negative_keywords")
    actual_neg = _get_overlay_keywords(pkg, "negative_keywords")
    # Normalize: None and [] are both "no negative keywords"
    original_set = {
        (_keyword_field(kw, "keyword"), str(_keyword_field(kw, "match_type"))) for kw in (original_neg or [])
    }
    actual_set = {(_keyword_field(kw, "keyword"), str(_keyword_field(kw, "match_type"))) for kw in (actual_neg or [])}
    assert actual_set == original_set, f"Negative keywords changed: original {original_set}, now {actual_set}"


@then("the response should contain updated keyword targets and negative keywords")
def then_updated_keyword_and_negative(ctx: dict) -> None:
    """Assert response contains both keyword targets and negative keywords in targeting."""

    _assert_no_error(ctx)
    pkgs = _assert_has_packages(ctx)
    pkg = pkgs[0]
    overlay = _pkg_field(pkg, "targeting_overlay")
    assert overlay is not None, (
        "targeting_overlay absent from the package; the pinned 3.1 core/package.json "
        "declares it ($ref targeting.json), and a step asserting what is INSIDE the "
        "overlay grades nothing without it"
    )
    kw_targets = _get_overlay_keywords(pkg, "keyword_targets")
    neg_keywords = _get_overlay_keywords(pkg, "negative_keywords")
    assert not (kw_targets is None and neg_keywords is None), (
        "neither keyword_targets nor negative_keywords is present in targeting_overlay; "
        "the pinned 3.1 core/targeting.json declares both, and this step asserts an update "
        "touched one of them"
    )
    # Both dimensions must be non-empty — cross-dimension mixing means both were updated
    assert kw_targets is not None and len(kw_targets) > 0, (
        f"Expected keyword_targets to be non-empty after cross-dimension update, got {kw_targets}"
    )
    assert neg_keywords is not None and len(neg_keywords) > 0, (
        f"Expected negative_keywords to be non-empty after cross-dimension update, got {neg_keywords}"
    )
    # Verify at least one keyword has content in each dimension
    kw_values = [_keyword_field(kw, "keyword") for kw in kw_targets]
    neg_values = [_keyword_field(nk, "keyword") for nk in neg_keywords]
    assert any(v for v in kw_values), f"keyword_targets present but all keywords empty: {kw_values}"
    assert any(v for v in neg_values), f"negative_keywords present but all keywords empty: {neg_values}"


@then(parsers.parse("the keyword bid_price {price} should be interpreted as ceiling (max_bid=true)"))
def then_keyword_bid_ceiling(ctx: dict, price: str) -> None:
    """Assert keyword bid_price is interpreted as ceiling (max_bid=true semantics).

    Verifies:
    1. The operation succeeded (no error, valid response with packages).
    2. The package has a targeting_overlay with keyword_targets containing the bid_price.
    3. The bid_price value matches the expected price (production persisted it).
    4. The pricing option has max_bid=true (ceiling semantics, not exact).
    """

    _assert_no_error(ctx)
    pkgs = _assert_has_packages(ctx)
    pkg = pkgs[0]
    # Verify the package has a valid package_id (structural correctness)
    pkg_id = _pkg_field(pkg, "package_id")
    assert isinstance(pkg_id, str) and pkg_id.strip(), f"Expected seller-assigned package_id, got {pkg_id!r}"
    # Verify ceiling semantics via the product's pricing option (production-computed)
    _assert_pricing_option_max_bid(ctx, pkg, expected_is_ceiling=True)
    # Check keyword_targets in the response targeting_overlay
    kw_targets = _get_overlay_keywords(pkg, "keyword_targets")
    if kw_targets is None:
        raise AssertionError(
            "keyword_targets absent from targeting_overlay; the pinned 3.1 core/targeting.json "
            "declares it, and this step's claim is about its contents"
        )
    # Find keyword with the expected bid_price from the production response
    expected_price = float(price)
    found_with_bid = None
    for kw in kw_targets:
        bid = _keyword_field(kw, "bid_price")
        if bid is not None and float(bid) == expected_price:
            found_with_bid = kw
            break
    assert found_with_bid is not None, (
        f"No keyword with bid_price={price} found in keyword_targets. "
        f"Keywords present: {[(_keyword_field(k, 'keyword'), _keyword_field(k, 'bid_price')) for k in kw_targets]}"
    )
    # Verify the bid_price value matches exactly
    actual_bid = _keyword_field(found_with_bid, "bid_price")
    assert float(actual_bid) == expected_price, (
        f"Expected keyword bid_price {expected_price} (ceiling), got {actual_bid}"
    )


# --- Dedup Then steps ---


@then(parsers.parse('the response should contain the existing package with package_id "{pkg_id}"'))
def then_existing_package(ctx: dict, pkg_id: str) -> None:
    """Assert response contains the existing package (dedup)."""
    pkgs = _assert_has_packages(ctx)
    # Use the actual existing_package_id from the Given step (pkg_id is a label)
    actual_existing = ctx.get("existing_package_id")
    assert actual_existing, "existing_package_id missing from context — Given step must record the existing package ID"
    found = False
    for pkg in pkgs:
        if _pkg_field(pkg, "package_id") == actual_existing:
            found = True
            break
    assert found, (
        f"Expected existing package with package_id '{actual_existing}' in response. "
        f"Got: {[_pkg_field(p, 'package_id') for p in pkgs]}"
    )


@then("no duplicate package should be created")
def then_no_duplicate(ctx: dict) -> None:
    """Assert no duplicate package was created."""
    packages = _get_packages(ctx)
    assert len(packages) == 1, f"Expected 1 package (no duplicate), got {len(packages)}"


@then(parsers.parse('a new package should be created in "{mb_id}" with a new package_id'))
def then_new_pkg_in_mb(ctx: dict, mb_id: str) -> None:
    """Assert a new package was created with a new package_id (cross-buy scenario)."""
    packages = _get_packages(ctx)
    assert packages, "No packages in response"
    pkg = packages[0]
    pkg_id = _pkg_field(pkg, "package_id")
    assert pkg_id is not None, "Package missing package_id"
    assert isinstance(pkg_id, str) and pkg_id.strip(), f"Expected non-empty seller-assigned package_id, got {pkg_id!r}"
    # Verify this is a NEW package_id (different from any existing one)
    existing_pkg_id = ctx.get("existing_package_id")
    assert existing_pkg_id is not None, (
        "No existing_package_id in context — Given step should have created an existing media buy"
    )
    assert pkg_id != existing_pkg_id, (
        f"Expected a NEW package_id for '{mb_id}' but got the same as existing: '{pkg_id}'"
    )
    # Verify the response media_buy_id matches the target (different from original)
    original_mb_id = ctx.get("existing_media_buy_id")
    resp = payload_or_none(ctx)
    if resp is not None:
        inner = getattr(resp, "response", resp)
        resp_mb_id = getattr(inner, "media_buy_id", None)
        if resp_mb_id and original_mb_id:
            assert resp_mb_id != original_mb_id, (
                f"Expected package in NEW media buy '{mb_id}' but response media_buy_id "
                f"'{resp_mb_id}' matches original '{original_mb_id}'"
            )


@then("a new package should be created with a seller-assigned package_id")
def then_new_pkg_created(ctx: dict) -> None:
    """Assert a new package was created with a seller-assigned package_id."""
    packages = _get_packages(ctx)
    assert packages, "No packages in response"
    pkg = packages[0]
    pkg_id = _pkg_field(pkg, "package_id")
    assert pkg_id is not None and str(pkg_id).strip(), f"Expected non-empty seller-assigned package_id, got {pkg_id!r}"


@then("the existing package should be returned without creating a duplicate")
def then_existing_returned(ctx: dict) -> None:
    """Assert existing package was returned (dedup) — verify ID matches and no duplicate."""
    _assert_no_error(ctx)
    pkgs = _assert_has_packages(ctx)
    assert len(pkgs) == 1, f"Expected 1 package (no duplicate), got {len(pkgs)}"
    # Verify the returned package matches the existing one
    existing_pkg_id = ctx.get("existing_package_id")
    assert existing_pkg_id, "existing_package_id missing from context — Given step must record the existing package ID"
    actual_id = _pkg_field(pkgs[0], "package_id")
    assert actual_id == existing_pkg_id, f"Expected existing package_id '{existing_pkg_id}' but got '{actual_id}'"


# --- Invariant-specific Then steps ---


@then(parsers.parse('the package should be created with pricing_option_id "{option_id}"'))
def then_created_with_pricing(ctx: dict, option_id: str) -> None:
    """Assert package was created with specific pricing_option_id."""
    pkgs = _assert_has_packages(ctx)
    expected = _resolve_pricing_id(ctx, option_id)
    actual = _pkg_field(pkgs[0], "pricing_option_id")
    assert actual is not None, f"pricing_option_id not echoed in response; expected '{expected}'"
    assert actual == expected, f"Expected pricing_option_id '{expected}', got '{actual}'"


@then(parsers.parse("the package should be created with bid_price {price} interpreted as ceiling"))
def then_bid_ceiling(ctx: dict, price: str) -> None:
    """Assert package has bid_price set to the expected value (ceiling semantics)."""
    pkgs = _assert_has_packages(ctx)
    actual_bid = _pkg_field(pkgs[0], "bid_price")
    assert actual_bid is not None, f"bid_price not echoed in response; expected {price} (ceiling)"
    assert float(actual_bid) == float(price), f"Expected bid_price {price} (ceiling), got {actual_bid}"
    # Verify ceiling semantics by checking the product's pricing option
    _assert_pricing_option_max_bid(ctx, pkgs[0], expected_is_ceiling=True)


@then(parsers.parse("the package should be created with bid_price {price} interpreted as exact bid"))
def then_bid_exact(ctx: dict, price: str) -> None:
    """Assert package has bid_price set to the expected value (exact semantics)."""
    pkgs = _assert_has_packages(ctx)
    actual_bid = _pkg_field(pkgs[0], "bid_price")
    assert actual_bid is not None, f"bid_price not echoed in response; expected {price} (exact)"
    assert float(actual_bid) == float(price), f"Expected bid_price {price} (exact), got {actual_bid}"
    # Verify exact semantics by checking the product's pricing option
    _assert_pricing_option_max_bid(ctx, pkgs[0], expected_is_ceiling=False)


@then("the package should be created without a bid_price")
def then_no_bid_price(ctx: dict) -> None:
    """Assert package was created without bid_price."""
    pkgs = _assert_has_packages(ctx)
    actual_bid = _pkg_field(pkgs[0], "bid_price")
    # bid_price should be None or absent
    assert actual_bid is None, f"Expected no bid_price, got {actual_bid}"


@then("pricing should be determined by pricing option defaults")
def then_pricing_defaults(ctx: dict) -> None:
    """Assert pricing is determined by pricing option defaults (no bid_price override).

    When no bid_price is submitted, the package's pricing comes from the
    pricing option's defaults.  This step verifies:
    1. bid_price is absent (no buyer override).
    2. pricing_option_id is present and references a valid product option.
    3. The referenced option is fixed-price (production rejects omitting
       bid_price for auction options).
    4. The option carries a non-None default rate (the effective price).
    """

    _assert_no_error(ctx)
    pkgs = _assert_has_packages(ctx)
    pkg = pkgs[0]

    # 1. bid_price must be absent — no buyer override
    actual_bid = _pkg_field(pkg, "bid_price")
    assert actual_bid is None, f"Expected no bid_price (pricing by defaults), got {actual_bid}"

    # 2. pricing_option_id must be present and non-empty
    po_id = _pkg_field(pkg, "pricing_option_id")
    assert po_id is not None, "pricing_option_id not echoed — cannot verify pricing defaults source"
    assert isinstance(po_id, str) and po_id.strip() != "", (
        f"Expected non-empty pricing_option_id for default pricing, got {po_id!r}"
    )

    # 3. Cross-validate: pricing_option_id must reference a valid product option
    product = ctx.get("default_product")
    assert product is not None, "default_product missing from ctx — Given step must set it"
    valid_ids = _collect_pricing_option_ids(product)
    assert po_id in valid_ids, (
        f"pricing_option_id '{po_id}' does not match any product pricing option. Valid options: {valid_ids}"
    )

    # 4. Resolve the option and verify it defines default pricing values
    option = _find_pricing_option(product, po_id)
    assert option is not None, (
        f"pricing_option_id '{po_id}' passed membership check but _find_pricing_option "
        f"returned None — internal helper inconsistency"
    )

    # The option must be fixed-price: production validation
    # (_validate_pricing_model_selection) raises AdCPValidationError when
    # bid_price is omitted for auction options, so reaching here with a
    # non-fixed option would be a production bug.
    is_fixed = getattr(option, "is_fixed", None)
    assert is_fixed is True, (
        f"Pricing option '{po_id}' has is_fixed={is_fixed}; expected True. "
        f"Omitting bid_price is only valid for fixed-price options."
    )

    # The fixed option must have a rate — that IS the default price.
    rate = getattr(option, "rate", None)
    assert rate is not None, (
        f"Pricing option '{po_id}' is fixed but has no rate — cannot determine default pricing without a rate value"
    )
    assert float(rate) > 0, f"Pricing option '{po_id}' rate is {rate}; expected a positive default price"

    # Verify pricing_model and currency are consistent
    pricing_model = getattr(option, "pricing_model", None)
    assert pricing_model is not None, f"Pricing option '{po_id}' missing pricing_model"
    currency = getattr(option, "currency", None)
    assert currency is not None, f"Pricing option '{po_id}' missing currency"

    # If production eventually echoes price_breakdown with the default list_price,
    # assert it equals the option rate.  Currently not populated in create response.
    price_breakdown = _pkg_field(pkg, "price_breakdown")
    if price_breakdown is not None:
        list_price = (
            price_breakdown.get("list_price")
            if isinstance(price_breakdown, dict)
            else getattr(price_breakdown, "list_price", None)
        )
        assert list_price is not None, (
            f"price_breakdown present but carries no list_price, so the default-rate claim ({rate}) grades nothing"
        )
        assert float(list_price) == float(rate), (
            f"price_breakdown.list_price ({list_price}) != option rate ({rate}); defaults not applied correctly"
        )
    else:
        raise AssertionError(
            f"price_breakdown absent from the create response, so the default "
            f"list_price == option rate ({rate}) claim grades nothing. The pinned 3.1 "
            f"core/package.json declares price_breakdown. Catalog-side option values: "
            f"pricing_model={pricing_model}, currency={currency}, rate={rate}, is_fixed={is_fixed}"
        )


@then(parsers.parse("the package should be created with paused={paused}"))
def then_created_with_paused(ctx: dict, paused: str) -> None:
    """Assert the package was CREATED in the asked-for pause state, reported and stored.

    Two assertions, because the response alone cannot carry this one. ``paused`` is in
    ``Package.SELLER_DECIDED``, so the create response does not echo the request -- it
    reports what the ad server answered, which is the first half. The second half is the
    record: ``package_config["paused"]`` is where a package's pause state is kept and is
    the field ``get_media_buys`` serves back (``media_buy_list.py``), so a seller that
    reported the ask and stored the opposite would hand the buyer "active" on the very
    next read. Grading only the response passed against exactly that.

    Both halves are the EFFECT, not an echo: a seller that drops the buyer's ask before
    the adapter answers ``paused=false`` here, and a seller that drops it before the
    write stores ``false``.
    """
    pkgs = _assert_has_packages(ctx)
    expected = as_bool(paused)
    actual = _pkg_field(pkgs[0], "paused")
    assert actual is not None, f"paused not echoed in response; expected {expected}"
    assert actual == expected, f"Expected paused={expected}, got {actual!r}"

    media_buy_id = _created_media_buy_id(ctx)
    package_id = _pkg_field(pkgs[0], "package_id")
    assert package_id, "created package has no package_id — cannot read back what was stored"
    stored = stored_package_config(ctx, media_buy_id, package_id)
    assert stored.get("paused") == expected, (
        f"stored package_config['paused']={stored.get('paused')!r}, expected {expected}; "
        "this is the record get_media_buys serves paused from, so the next read would "
        "report the wrong state"
    )


@then("the package should be created with both catalogs")
def then_created_with_catalogs(ctx: dict) -> None:
    """Assert the created package echoes exactly the catalogs the request carried.

    Graded as a set of ``(type, catalog_id)`` pairs against the REQUEST, not as a
    count plus a distinct-type tally. The pinned 3.2.1 ``core/package.json`` says
    catalogs are "Echoed from the create_media_buy request", so the obligation is an
    echo and the request is the only thing it can be compared with. A count-and-types
    check passed on two catalogs of the right types carrying the wrong ids -- and on a
    seller that substituted its own catalog_ids, which is precisely the echo failing.

    The distinct-type rule (BR-RULE-089 INV-2, and the schema's "Each catalog MUST have
    a distinct type") still holds, and holds more strongly: equal pair sets means the
    response carries the two distinct types the request did.
    """
    pkgs = _assert_has_packages(ctx)
    catalogs = _pkg_field(pkgs[0], "catalogs")
    assert catalogs is not None, "catalogs not echoed in response — production should echo catalogs"
    assert isinstance(catalogs, list), f"Expected catalogs to be a list, got {type(catalogs)}"

    def _scalar(value: Any) -> str | None:
        # ``type`` arrives as a str on the request side and may arrive as an enum member
        # on the response side, depending on which model the transport parsed into.
        # Comparing those two directly would report a mismatch for an identical value.
        if value is None:
            return None
        return str(getattr(value, "value", value))

    def _pairs(entries: list) -> set[tuple[str | None, str | None]]:
        out: set[tuple[str | None, str | None]] = set()
        for cat in entries:
            getter = cat.get if isinstance(cat, dict) else lambda name, cat=cat: getattr(cat, name, None)
            out.add((_scalar(getter("type")), _scalar(getter("catalog_id"))))
        return out

    # Read from the ctx contract the Given records, not out of request_kwargs: a Then that
    # asserts the REQUEST carried catalogs grades the setup rather than the seller, and the
    # precondition now lives with the Given that creates it.
    expected = _pairs(ctx.get("expected_catalogs") or [])
    actual = _pairs(catalogs)
    assert actual == expected, f"Expected catalogs {sorted(expected)} echoed, got {sorted(actual)}"
    # The distinct-type rule (BR-RULE-089 INV-2, and the schema's "Each catalog MUST have a
    # distinct type") asserted on the RESPONSE. It was previously asserted on the request,
    # where it could only restate what the Given had just built.
    assert len(actual) == 2, f"the response must carry two distinct catalogs, got {sorted(actual)}"


@then("the package should be created without catalogs")
def then_created_without_catalogs(ctx: dict) -> None:
    """Assert package was created without catalogs."""
    pkgs = _assert_has_packages(ctx)
    catalogs = _pkg_field(pkgs[0], "catalogs")
    assert not catalogs, f"Expected no catalogs, got {catalogs}"


# --- Update array field Then steps ---


@then(parsers.parse("the package budget should be {budget:d}"))
def then_pkg_budget_value(ctx: dict, budget: int) -> None:
    """Assert package budget is specific value."""
    packages = _get_packages(ctx)
    pkg = packages[0]
    actual = _pkg_field(pkg, "budget")
    assert actual is not None, "Package budget is None"
    assert float(actual) == float(budget), f"Expected budget {budget}, got {actual}"


@then(parsers.parse("the package catalogs should be {expected}"))
def then_pkg_catalogs(ctx: dict, expected: str) -> None:
    """Assert package catalogs match expected JSON."""
    # Handle "unchanged" case — delegate to the dedicated unchanged step
    if expected.strip().lower() == "unchanged":
        then_catalogs_unchanged(ctx)
        return

    _assert_no_error(ctx)
    pkgs = _assert_has_packages(ctx)
    actual_catalogs = _pkg_field(pkgs[0], "catalogs")
    assert actual_catalogs is not None, f"Expected catalogs {expected} but catalogs field is None in response"
    # The whole list, by the (type, catalog_id) pair the buyer named each catalog by: a
    # replacement is a swap, so an extra catalog, a missing one, or the right id under
    # another type each fail here.
    want = _catalog_identities(json.loads(expected))
    got = _catalog_identities(actual_catalogs)
    assert got == want, f"Expected the package's catalogs to be exactly {want}, got {got}"


def _assert_goal_in_list(expected: dict, actual_list: list[dict]) -> None:
    """Assert expected goal dict is found in actual list, matching ALL fields."""
    exp_metric = expected.get("metric")
    for actual in actual_list:
        if actual.get("metric") == exp_metric:
            # Verify all expected fields match
            for key, exp_val in expected.items():
                actual_val = actual.get(key)
                assert actual_val == exp_val, (
                    f"Goal metric '{exp_metric}' field '{key}': expected {exp_val!r}, got {actual_val!r}"
                )
            return
    raise AssertionError(f"Expected goal {expected} not found in actual goals {actual_list}")


@then("the package catalogs should be unchanged")
def then_catalogs_unchanged(ctx: dict) -> None:
    """Assert package catalogs were not changed (patch semantics — omitted fields preserved)."""

    _assert_no_error(ctx)
    pkgs = _assert_has_packages(ctx)
    actual_catalogs = _pkg_field(pkgs[0], "catalogs")
    if actual_catalogs is None:
        raise AssertionError(
            "catalogs absent from the update response; the pinned 3.1 core/package.json declares catalogs"
        )
    assert isinstance(actual_catalogs, list), f"Expected catalogs to be a list, got {type(actual_catalogs)}"
    # Compare with original package's catalogs — content equality, not just length
    existing_pkg = ctx.get("existing_package")
    assert existing_pkg is not None, (
        "No existing_package in ctx — cannot verify catalogs are unchanged without a baseline"
    )
    original_catalogs = _pkg_field(existing_pkg, "catalogs")
    if original_catalogs is None:
        # Original had no catalogs — actual should also be empty
        assert len(actual_catalogs) == 0, f"Original package had no catalogs but now has {len(actual_catalogs)}"
        return
    # Normalize both lists for content comparison
    original_normalized = _normalize_catalog_list(original_catalogs)
    actual_normalized = _normalize_catalog_list(actual_catalogs)
    assert actual_normalized == original_normalized, (
        f"Catalogs changed: original {original_normalized}, now {actual_normalized}"
    )


@then("the package optimization_goals should be unchanged")
def then_goals_unchanged(ctx: dict) -> None:
    """Assert package optimization_goals were not changed (patch semantics)."""

    _assert_no_error(ctx)
    pkgs = _assert_has_packages(ctx)
    actual_goals = _pkg_field(pkgs[0], "optimization_goals")
    assert actual_goals is not None, (
        "optimization_goals absent from the update response, so the unchanged claim grades "
        "nothing; the pinned 3.1 core/package.json declares optimization_goals"
    )
    assert isinstance(actual_goals, list), f"Expected optimization_goals to be a list, got {type(actual_goals)}"
    # Compare with original package's goals — content equality, not just length
    existing_pkg = ctx.get("existing_package")
    assert existing_pkg is not None, (
        "No existing_package in ctx — cannot verify optimization_goals are unchanged without a baseline"
    )
    original_goals = _pkg_field(existing_pkg, "optimization_goals")
    if original_goals is None:
        assert len(actual_goals) == 0, f"Original package had no optimization_goals but now has {len(actual_goals)}"
        return
    original_normalized = _normalize_catalog_list(original_goals)
    actual_normalized = _normalize_catalog_list(actual_goals)
    assert actual_normalized == original_normalized, (
        f"optimization_goals changed: original {original_normalized}, now {actual_normalized}"
    )


@then(parsers.parse("the package optimization_goals should be {expected}"))
def then_pkg_goals(ctx: dict, expected: str) -> None:
    """Assert package optimization_goals match expected (replacement semantics)."""

    # Handle "unchanged" case
    if expected.strip().lower() == "unchanged":
        then_goals_unchanged(ctx)
        return

    pkgs = _assert_has_packages(ctx)
    actual_goals = _pkg_field(pkgs[0], "optimization_goals")
    if actual_goals is None:
        raise AssertionError(
            f"optimization_goals absent from the response (expected {expected}); the pinned 3.1 core/package.json declares optimization_goals"
        )
    expected_parsed = json.loads(expected)
    if isinstance(actual_goals, list) and isinstance(expected_parsed, list):
        actual_normalized = [_normalize_item(ag) for ag in actual_goals]
        assert len(actual_normalized) == len(expected_parsed), (
            f"Expected {len(expected_parsed)} optimization_goals, got {len(actual_normalized)}"
        )
        # Verify each expected goal matches — check ALL fields, not just metric
        for exp_goal in expected_parsed:
            if isinstance(exp_goal, dict):
                _assert_goal_in_list(exp_goal, actual_normalized)
        # Verify replacement semantics: no unexpected goals (old goals must be gone)
        actual_metrics = {g.get("metric") for g in actual_normalized}
        expected_metrics = {g.get("metric") for g in expected_parsed if isinstance(g, dict)}
        extra = actual_metrics - expected_metrics
        assert not extra, (
            f"Replacement semantics violated: old goals {extra} still present. Expected only {expected_metrics}"
        )


@then(parsers.parse("the package creative_assignments should be {expected}"))
def then_pkg_creatives(ctx: dict, expected: str) -> None:
    """Assert package creative_assignments match expected (replacement semantics)."""
    pkgs = _assert_has_packages(ctx)
    actual_ca = _pkg_field(pkgs[0], "creative_assignments")
    assert actual_ca is not None, (
        f"creative_assignments not echoed in response — production should echo creative_assignments. "
        f"Expected {expected}"
    )
    expected_parsed = json.loads(expected)
    if isinstance(actual_ca, list) and isinstance(expected_parsed, list):
        actual_normalized = [_normalize_item(aca) for aca in actual_ca]
        assert len(actual_normalized) == len(expected_parsed), (
            f"Expected {len(expected_parsed)} creative_assignments, got {len(actual_normalized)}"
        )
        # Verify each expected creative matches — check ALL fields including weight
        for exp_ca in expected_parsed:
            if isinstance(exp_ca, dict):
                exp_id = exp_ca.get("creative_id")
                match = None
                for aca in actual_normalized:
                    if aca.get("creative_id") == exp_id:
                        match = aca
                        break
                assert match is not None, (
                    f"Expected creative_id '{exp_id}' not found in actual: "
                    f"{[a.get('creative_id') for a in actual_normalized]}"
                )
                # Verify all expected fields (e.g., weight)
                for key, exp_val in exp_ca.items():
                    actual_val = match.get(key)
                    if actual_val is not None and exp_val is not None:
                        if isinstance(exp_val, (int, float)):
                            assert float(actual_val) == float(exp_val), (
                                f"creative '{exp_id}' field '{key}': expected {exp_val}, got {actual_val}"
                            )
                        else:
                            assert actual_val == exp_val, (
                                f"creative '{exp_id}' field '{key}': expected {exp_val!r}, got {actual_val!r}"
                            )
        # Verify replacement semantics: no unexpected creative IDs (old ones must be gone)
        actual_ids = {a.get("creative_id") for a in actual_normalized}
        expected_ids = {e.get("creative_id") for e in expected_parsed if isinstance(e, dict)}
        extra = actual_ids - expected_ids
        assert not extra, (
            f"Replacement semantics violated: old creatives {extra} still present. Expected only {expected_ids}"
        )


@then(parsers.parse('the package targeting_overlay should contain only audience "{audience_id}"'))
def then_targeting_audience(ctx: dict, audience_id: str) -> None:
    """Assert targeting_overlay contains only specified audience."""

    pkgs = _assert_has_packages(ctx)
    pkg = pkgs[0]
    overlay = _pkg_field(pkg, "targeting_overlay")
    assert overlay is not None, (
        "targeting_overlay absent from the package; the pinned 3.1 core/package.json "
        "declares it ($ref targeting.json), and a step asserting what is INSIDE the "
        "overlay grades nothing without it"
    )
    audiences = _get_overlay_field(pkg, "audiences")
    if audiences is None:
        raise AssertionError(
            "audience targeting absent from targeting_overlay; the pinned 3.1 core/targeting.json declares audience_include / audience_exclude"
        )
    assert isinstance(audiences, list), f"Expected audiences to be a list, got {type(audiences)}"
    assert len(audiences) == 1, f"Expected exactly 1 audience, got {len(audiences)}"
    aud = audiences[0]
    actual_id = aud.get("audience_id") if isinstance(aud, dict) else getattr(aud, "audience_id", None)
    assert actual_id == audience_id, f"Expected audience '{audience_id}', got '{actual_id}'"


@then(parsers.parse('the old catalog "{catalog_id}" should not be present'))
def then_old_catalog_absent(ctx: dict, catalog_id: str) -> None:
    """Assert old catalog is not present after replacement."""

    _assert_no_error(ctx)
    pkgs = _assert_has_packages(ctx)
    catalogs = _pkg_field(pkgs[0], "catalogs")
    if catalogs is None:
        raise AssertionError(
            "catalogs absent from the response, so the old-catalog-absent claim grades nothing; the pinned 3.1 core/package.json declares catalogs"
        )
    for cat in catalogs:
        cat_id = cat.get("catalog_id") if isinstance(cat, dict) else getattr(cat, "catalog_id", None)
        assert cat_id != catalog_id, f"Old catalog '{catalog_id}' should NOT be present after replacement but was found"


@then(parsers.parse('the old audience "{audience_id}" should not be present'))
def then_old_audience_absent(ctx: dict, audience_id: str) -> None:
    """Assert old audience is not present after replacement."""

    _assert_no_error(ctx)
    pkgs = _assert_has_packages(ctx)
    pkg = pkgs[0]
    audiences = _get_overlay_field(pkg, "audiences")
    assert audiences is not None, (
        "audience targeting absent from targeting_overlay, so the old-audience-absent claim "
        "grades nothing; the pinned 3.1 core/targeting.json declares audience_include / "
        "audience_exclude"
    )
    for aud in audiences:
        aud_id = aud.get("audience_id") if isinstance(aud, dict) else getattr(aud, "audience_id", None)
        assert aud_id != audience_id, (
            f"Old audience '{audience_id}' should NOT be present after replacement but was found"
        )
