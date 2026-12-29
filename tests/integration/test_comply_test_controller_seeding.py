"""comply_test_controller slice 1: list_scenarios and the three seed scenarios, against a real database.

Integration, not BDD, for one reason: the controller has no registry row in the test
process (it exists only on a deployment that opts in), so no transport can reach it here.
The surfaces themselves are graded in ``tests/unit/test_comply_test_controller_surfaces.py``
and, end to end, by the storyboard job, whose runner seeds through this code.

Spec: AdCP docs/building/by-layer/L3/comply-test-controller.mdx at the pinned version,
§ seed_product, § seed_pricing_option, § "Seeding semantics and ordering", § "Error codes".
"""

from __future__ import annotations

import pytest

from tests.harness.comply_test_controller import ComplyTestControllerEnv

pytestmark = pytest.mark.requires_db


_SANDBOX_ACCOUNT = {
    "brand": {"domain": "acmeoutdoor.example"},
    "operator": "pinnacle-agency.example",
    "billing": "operator",
    "status": "active",
    "sandbox": True,
}
_PRODUCT = {
    "name": "Seeded preroll",
    "delivery_type": "non_guaranteed",
    "channels": ["olv"],
    "format_options": [
        {"format_option_id": "video_30s", "format_kind": "video_hosted", "params": {"duration_ms_exact": 30000}}
    ],
}
_PRICING = {"pricing_model": "cpm", "currency": "USD", "floor_price": 22.0}


def _authorized_tenant(env: ComplyTestControllerEnv, *, sandbox: bool = True):
    from tests.factories.publisher import authorize_properties

    tenant = env.setup_caller(sandbox=sandbox)
    authorize_properties(tenant, "outdoormagazine.example", [("outdoormagazine_example", ())])
    return tenant


def test_list_scenarios_names_exactly_what_is_implemented(integration_db) -> None:
    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        result = env.call_impl("list_scenarios")
    from src.compliance_testing import SCENARIOS

    assert result.success is True
    assert result.scenarios == list(SCENARIOS)
    assert {"seed_account", "seed_product", "seed_pricing_option"} <= set(result.scenarios)


def test_unknown_scenario_is_a_coverage_gap_not_a_schema_error(integration_db) -> None:
    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        result = env.call_impl("force_media_buy_status", {"media_buy_id": "mb_1", "status": "active"})
    assert (result.success, result.error) == (False, "UNKNOWN_SCENARIO")


def _every_scenario() -> tuple[str, ...]:
    """Every scenario the store implements, plus discovery and one it does not: read off the store's overrides."""
    from src.compliance_testing import SCENARIOS

    return ("list_scenarios", *SCENARIOS, "force_creative_status")


_EVERY_SCENARIO = _every_scenario()
_ANY_PARAMS = {
    "account_id": "acct_written",
    "product_id": "p_written",
    "pricing_option_id": "po_written",
    "creative_id": "c1",
    "status": "approved",
}


def _params_for(scenario: str) -> dict:
    fixtures = {"seed_account": _SANDBOX_ACCOUNT, "seed_product": _PRODUCT, "seed_pricing_option": _PRICING}
    return {**_ANY_PARAMS, "fixture": fixtures.get(scenario, {})}


@pytest.mark.parametrize("scenario", _EVERY_SCENARIO)
def test_a_live_account_is_refused_before_any_write(integration_db, scenario: str) -> None:
    """FORBIDDEN before dispatch, for known and unknown scenarios alike, on the account the request names.

    The caller holds a sandbox account AND a live one, and the request names the live one:
    the gate keys on the targeted account, so holding a sandbox account elsewhere does not
    open it. Nothing may be written: no account, no grant, no product, and the previous
    storyboard's seeds are not retired either.
    """
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env, sandbox=True)
        env.call_impl("seed_product", {"product_id": "p_before", "fixture": _PRODUCT}, storyboard="earlier")
        env.call_impl(
            "seed_pricing_option", {"product_id": "p_before", "pricing_option_id": "cpm", "fixture": _PRICING}
        )
        env.setup_caller(sandbox=False)
        before = env.accessible_account_ids()
        result = env.call_impl(
            scenario,
            _params_for(scenario),
            account={"account_id": env.caller_account_id(False), "sandbox": True},
            storyboard="later",
        )
        after = env.accessible_account_ids()
        still_offered = env.is_offered("p_before")
        written = env.is_offered("p_written")
    assert (result.success, result.error) == (False, "FORBIDDEN")
    assert "live" in result.error_detail
    assert after == before
    assert still_offered is True
    assert written is False


@pytest.mark.parametrize("scenario", _EVERY_SCENARIO)
def test_an_account_the_caller_does_not_hold_is_refused(integration_db, scenario: str) -> None:
    """comply-controller-mode-gate.yaml's shape: a principal holding only a live account sends the sandbox key."""
    with ComplyTestControllerEnv() as env:
        env.setup_caller(sandbox=False)
        result = env.call_impl(scenario, _params_for(scenario))
    assert (result.success, result.error) == (False, "FORBIDDEN")
    assert "ACCOUNT_NOT_FOUND" in result.error_detail


def test_a_bare_assertion_discovers_but_never_writes(integration_db) -> None:
    """``{sandbox: true}`` names no account: the runner's negative probes send it.

    A caller holding a sandbox account may discover and be told a scenario is unknown
    (deterministic-testing.yaml, controller_validation), but a seed needs the account it
    targets, so it is refused and writes nothing.
    """
    bare = {"sandbox": True}
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        listed = env.call_impl("list_scenarios", account=bare)
        unknown = env.call_impl("nonexistent_scenario", {}, account=bare)
        seeded = env.call_impl("seed_product", {"product_id": "p_bare", "fixture": _PRODUCT}, account=bare)
        written = env.is_offered("p_bare")
    assert listed.success is True
    assert (unknown.success, unknown.error) == (False, "UNKNOWN_SCENARIO")
    assert (seeded.success, seeded.error) == (False, "FORBIDDEN")
    assert written is False


def test_a_bare_assertion_from_a_live_mode_caller_is_refused(integration_db) -> None:
    """comply-controller-mode-gate.yaml: the denial comes from the caller's own accounts being live."""
    with ComplyTestControllerEnv() as env:
        env.setup_caller(sandbox=False)
        result = env.call_impl("list_scenarios", account={"sandbox": True})
    assert (result.success, result.error) == (False, "FORBIDDEN")


def test_correlation_changes_neither_ownership_nor_visibility(integration_db) -> None:
    from src.core.database.repositories.uow import ProductUoW

    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        assert env.call_impl("seed_product", {"product_id": "p_first", "fixture": _PRODUCT}, storyboard="first").success
        assert not env.is_offered("p_first")
        assert env.call_impl(
            "seed_pricing_option",
            {"product_id": "p_first", "pricing_option_id": "cpm", "fixture": _PRICING},
            storyboard="second",
        ).success
        assert env.is_offered("p_first")
        with ProductUoW(env.identity.tenant_id) as uow:
            assert not uow.list_offered(["p_first"], sandbox_principal_id="other")
            assert not uow.list_offered(["p_first"])


def test_revoking_the_seed_account_hides_its_products_even_with_another_sandbox_grant(integration_db):
    from src.core.database.repositories.uow import AccountUoW
    from tests.factories.account import seed_default_account

    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        seed_default_account(
            env.identity.tenant_id,
            env.identity.principal_id,
            account_id="other_sandbox",
            natural_key=("other.example", env.CALLER_OPERATOR, True),
        )
        assert env.call_impl("seed_product", {"product_id": "revoked", "fixture": _PRODUCT}).success
        assert env.call_impl(
            "seed_pricing_option", {"product_id": "revoked", "pricing_option_id": "cpm", "fixture": _PRICING}
        ).success
        assert env.is_offered("revoked")
        with AccountUoW(env.identity.tenant_id) as uow:
            assert uow.accounts is not None
            assert uow.accounts.revoke_access(env.identity.principal_id, env.caller_account_id(True))
        assert "other_sandbox" in env.accessible_account_ids()
        assert not env.is_offered("revoked")


@pytest.mark.parametrize("key,value", [("collections", ["another"]), ("collection_targeting_allowed", True)])
def test_seed_compares_even_fields_without_columns(integration_db, key, value) -> None:
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        assert env.call_impl("seed_product", {"product_id": "p", "fixture": _PRODUCT}).success
        result = env.call_impl("seed_product", {"product_id": "p", "fixture": {**_PRODUCT, key: value}})
        assert (result.success, result.error) == (False, "INVALID_PARAMS")
        assert key in result.error_detail


def test_failed_seed_cannot_claim_an_ordinary_product_or_mutate_its_prices(integration_db, monkeypatch):
    from adcp.server import TestControllerError

    from src.compliance_testing import seeding
    from src.core.database.models import PricingOption, Product
    from tests.factories import ProductFactory

    def refuse(*args):
        raise TestControllerError("INVALID_PARAMS", "rejected after insert")

    with ComplyTestControllerEnv() as env:
        tenant = _authorized_tenant(env)
        with monkeypatch.context() as m:
            m.setattr(seeding, "_refuse_unoffered", refuse)
            result = env.call_impl("seed_product", {"product_id": "ordinary", "fixture": _PRODUCT})
        assert not result.success
        ProductFactory(tenant=tenant, product_id="ordinary")
        price = env.call_impl(
            "seed_pricing_option", {"product_id": "ordinary", "pricing_option_id": "foreign", "fixture": _PRICING}
        )
        assert (price.success, price.error) == (False, "INVALID_PARAMS")
        assert not env.query(PricingOption, product_id="ordinary", pricing_option_id="foreign")
        assert env.call_impl("seed_product", {"product_id": "other", "fixture": _PRODUCT}, storyboard="next").success
        assert env.query(Product, product_id="ordinary")


@pytest.mark.parametrize(
    "url",
    [
        "https://untrusted.example/mcp",
        "https://test-agent.adcontextprotocol.org/governance/creative-features/mcp?redirect=1",
        "https://governance.encypher.seller.example",
    ],
)
def test_a_fixture_cannot_authorize_its_own_verifier(integration_db, url):
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        policy = {"accepted_verifiers": [{"agent_url": url, "feature_id": "ai_generated"}]}
        result = env.call_impl(
            "seed_product", {"product_id": "untrusted", "fixture": {**_PRODUCT, "creative_policy": policy}}
        )
        assert (result.success, result.error) == (False, "INVALID_PARAMS")
        assert not env.is_offered("untrusted")


def test_seed_account_creates_a_sandbox_account_the_caller_can_name(integration_db) -> None:
    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        first = env.call_impl("seed_account", {"account_id": "acct_seeded_sandbox", "fixture": _SANDBOX_ACCOUNT})
        again = env.call_impl("seed_account", {"account_id": "acct_seeded_sandbox", "fixture": _SANDBOX_ACCOUNT})
        diverged = env.call_impl(
            "seed_account",
            {"account_id": "acct_seeded_sandbox", "fixture": {**_SANDBOX_ACCOUNT, "status": "suspended"}},
        )
        accessible = env.accessible_account_ids()
    assert first.success is True
    assert "acct_seeded_sandbox" in accessible
    assert again.success is True
    assert (diverged.success, diverged.error) == (False, "INVALID_PARAMS")
    assert "status" in diverged.error_detail


def test_seed_account_never_changes_a_live_account(integration_db) -> None:
    from adcp.types import BrandReference

    from tests.factories.account import AccountFactory

    with ComplyTestControllerEnv() as env:
        tenant = env.setup_caller()
        AccountFactory(
            tenant_id=tenant.tenant_id,
            account_id="acct_live",
            brand=BrandReference(domain="acmeoutdoor.example"),
            operator="pinnacle-agency.example",
            sandbox=False,
        )
        result = env.call_impl(
            "seed_account",
            {"account_id": "acct_live", "fixture": {**_SANDBOX_ACCOUNT, "sandbox": False, "status": "suspended"}},
        )
    assert (result.success, result.error) == (False, "FORBIDDEN")


def test_seeded_product_and_pricing_option_are_served_by_get_products(integration_db) -> None:
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        product = env.call_impl("seed_product", {"product_id": "sports_preroll_q2", "fixture": _PRODUCT})
        pricing = env.call_impl(
            "seed_pricing_option",
            {"product_id": "sports_preroll_q2", "pricing_option_id": "cpm_non_guaranteed", "fixture": _PRICING},
        )
        reseed = env.call_impl("seed_product", {"product_id": "sports_preroll_q2", "fixture": _PRODUCT})
        served = env.offered_product("sports_preroll_q2")
    assert product.success is True and pricing.success is True and reseed.success is True
    assert served is not None
    assert served.name == "Seeded preroll"
    options = {option.pricing_option_id: option for option in served.pricing_options}
    assert options["cpm_non_guaranteed"].floor_price == 22.0
    assert options["cpm_non_guaranteed"].currency == "USD"


def test_seeded_reporting_capabilities_are_served(integration_db) -> None:
    """A fixture's ``reporting_capabilities`` is stored, not replaced by the NULL-row default."""
    reporting = {
        "available_reporting_frequencies": ["hourly"],
        "expected_delay_minutes": 60,
        "timezone": "UTC",
        "supports_webhooks": False,
        "available_metrics": ["impressions", "clicks"],
        "date_range_support": "date_range",
    }
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        env.call_impl(
            "seed_product", {"product_id": "p_reporting", "fixture": {**_PRODUCT, "reporting_capabilities": reporting}}
        )
        env.call_impl(
            "seed_pricing_option",
            {"product_id": "p_reporting", "pricing_option_id": "cpm", "fixture": _PRICING},
        )
        served = env.offered_product("p_reporting")
    assert served is not None
    assert served.reporting_capabilities.expected_delay_minutes == 60
    assert [metric.value for metric in served.reporting_capabilities.available_metrics] == ["impressions", "clicks"]


def test_a_partial_reporting_capabilities_fixture_takes_the_seller_defaults(integration_db) -> None:
    """Fixtures state the fields a storyboard grades; the rest take the NULL-row defaults, and a re-seed matches."""
    fixture = {**_PRODUCT, "reporting_capabilities": {"supports_webhooks": True}}
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        env.call_impl("seed_product", {"product_id": "p_partial_reporting", "fixture": fixture})
        priced = env.call_impl(
            "seed_pricing_option",
            {"product_id": "p_partial_reporting", "pricing_option_id": "cpm", "fixture": _PRICING},
        )
        again = env.call_impl("seed_product", {"product_id": "p_partial_reporting", "fixture": fixture})
        served = env.offered_product("p_partial_reporting")
    assert (priced.success, again.success) == (True, True), (priced, again)
    assert served.reporting_capabilities.supports_webhooks is True
    assert served.reporting_capabilities.expected_delay_minutes == 1440


def test_reseeding_a_product_with_a_diverging_fixture_is_refused(integration_db) -> None:
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        env.call_impl("seed_product", {"product_id": "p1", "fixture": _PRODUCT})
        result = env.call_impl("seed_product", {"product_id": "p1", "fixture": {**_PRODUCT, "channels": ["display"]}})
    assert (result.success, result.error) == (False, "INVALID_PARAMS")
    assert "channels" in result.error_detail


def test_pricing_option_for_an_unseeded_product_is_refused(integration_db) -> None:
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        result = env.call_impl(
            "seed_pricing_option", {"product_id": "never_seeded", "pricing_option_id": "x", "fixture": _PRICING}
        )
    assert (result.success, result.error) == (False, "INVALID_PARAMS")


def test_a_tenant_on_a_real_ad_server_is_refused(integration_db) -> None:
    with ComplyTestControllerEnv(ad_server="google_ad_manager") as env:
        env.setup_caller()
        result = env.call_impl("seed_product", {"product_id": "p1", "fixture": _PRODUCT})
    assert (result.success, result.error) == (False, "FORBIDDEN")


def test_seed_account_never_grants_a_live_account_the_caller_does_not_hold(integration_db) -> None:
    """An equivalent fixture for someone else's live account is still FORBIDDEN, and grants nothing."""
    from adcp.types import BrandReference

    from tests.factories.account import AccountFactory

    live = {**_SANDBOX_ACCOUNT, "sandbox": False}
    with ComplyTestControllerEnv() as env:
        tenant = env.setup_caller()
        AccountFactory(
            tenant_id=tenant.tenant_id,
            account_id="acct_someone_elses_live",
            brand=BrandReference(domain="acmeoutdoor.example"),
            operator="pinnacle-agency.example",
            sandbox=False,
            status="active",
            billing="operator",
        )
        result = env.call_impl("seed_account", {"account_id": "acct_someone_elses_live", "fixture": live})
        accessible = env.accessible_account_ids()
    assert (result.success, result.error) == (False, "FORBIDDEN")
    assert "acct_someone_elses_live" not in accessible


def test_seed_product_keeps_a_fixture_property_selection(integration_db) -> None:
    """A by_id selector sells the named properties, and is what a re-seed is compared against."""
    selector = {
        "publisher_domain": "outdoormagazine.example",
        "selection_type": "by_id",
        "property_ids": ["outdoormagazine_example"],
    }
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        seeded = env.call_impl(
            "seed_product", {"product_id": "p_by_id", "fixture": {**_PRODUCT, "publisher_properties": [selector]}}
        )
        reseeded = env.call_impl(
            "seed_product",
            {
                "product_id": "p_by_id",
                "fixture": {**_PRODUCT, "publisher_properties": [{**selector, "selection_type": "all"}]},
            },
        )
        stored = env.publisher_selectors("p_by_id")
    assert seeded.success is True
    assert (reseeded.success, reseeded.error) == (False, "INVALID_PARAMS")
    assert stored == [selector]


def test_an_auction_cpv_floor_is_served_as_its_floor_price(integration_db) -> None:
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        env.call_impl("seed_product", {"product_id": "p_cpv", "fixture": _PRODUCT})
        pricing = env.call_impl(
            "seed_pricing_option",
            {
                "product_id": "p_cpv",
                "pricing_option_id": "cpv_auction",
                "fixture": {
                    "pricing_model": "cpv",
                    "currency": "USD",
                    "floor_price": 0.02,
                    "parameters": {"view_threshold": 0.5},
                },
            },
        )
        assert pricing.success is True, pricing.error_detail
        served = env.offered_product("p_cpv")
    assert served.pricing_options[0].floor_price == 0.02


def test_a_price_the_seller_would_round_is_refused(integration_db) -> None:
    """rate is DECIMAL(10, 2): a third decimal would be served rounded, so the seed refuses it."""
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        env.call_impl("seed_product", {"product_id": "p_precise", "fixture": _PRODUCT})
        result = env.call_impl(
            "seed_pricing_option",
            {
                "product_id": "p_precise",
                "pricing_option_id": "cpm_precise",
                "fixture": {"pricing_model": "cpm", "currency": "USD", "fixed_price": 0.015},
            },
        )
    assert (result.success, result.error) == (False, "INVALID_PARAMS")
    assert "precision" in result.error_detail


def test_storyboard_reset_only_clears_the_runners_own_seeds(integration_db) -> None:
    from tests.storyboard.catalog import reset_products

    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        assert env.call_impl("seed_product", {"product_id": "fixture", "fixture": _PRODUCT}).success
        assert env.call_impl(
            "seed_pricing_option", {"product_id": "fixture", "pricing_option_id": "cpm", "fixture": _PRICING}
        ).success
        tenant = env.identity.tenant_id
        principal = env.identity.principal_id
        reset_products(tenant, "other")
        reset_products("other", principal)
        assert env.is_offered("fixture")
        reset_products(tenant, principal)
        assert not env.is_offered("fixture")
        assert env.call_impl("seed_product", {"product_id": "fixture", "fixture": {"name": "next"}}).success
