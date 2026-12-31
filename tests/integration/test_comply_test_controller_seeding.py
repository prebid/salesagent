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
_CREATIVE = {"status": "approved", "format_kind": "image"}
_MEDIA_BUY = {"status": "active", "currency": "USD", "total_budget": 5000}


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
    "creative_id": "c_written",
    "media_buy_id": "mb_written",
    "status": "approved",
}


def _params_for(scenario: str) -> dict:
    fixtures = {
        "seed_account": _SANDBOX_ACCOUNT,
        "seed_product": _PRODUCT,
        "seed_pricing_option": _PRICING,
        "seed_creative": _CREATIVE,
        "seed_media_buy": _MEDIA_BUY,
    }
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
        env.assert_no_seed("acct_written", "p_written", "po_written")
        buy_written = env.media_buy("mb_written")
        creative_written = env.creative_status("c_written")
    assert (result.success, result.error) == (False, "FORBIDDEN")
    assert "live" in result.error_detail
    assert after == before
    assert still_offered is True
    assert (buy_written, creative_written) == (None, None)


@pytest.mark.parametrize("scenario", _EVERY_SCENARIO)
def test_an_account_the_caller_does_not_hold_is_refused(integration_db, scenario: str) -> None:
    """comply-controller-mode-gate.yaml's shape: a principal holding only a live account sends the sandbox key."""
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env, sandbox=False)
        before = env.accessible_account_ids()
        result = env.call_impl(scenario, _params_for(scenario))
        env.assert_no_seed("acct_written", "p_written", "po_written")
        assert env.accessible_account_ids() == before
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
        env.assert_no_seed("acct_written", "p_bare", "po_written")
    assert listed.success is True
    assert (unknown.success, unknown.error) == (False, "UNKNOWN_SCENARIO")
    assert (seeded.success, seeded.error) == (False, "FORBIDDEN")


def test_a_bare_assertion_from_a_live_mode_caller_is_refused(integration_db) -> None:
    """comply-controller-mode-gate.yaml: the denial comes from the caller's own accounts being live."""
    with ComplyTestControllerEnv() as env:
        env.setup_caller(sandbox=False)
        result = env.call_impl("list_scenarios", account={"sandbox": True})
    assert (result.success, result.error) == (False, "FORBIDDEN")


def test_correlation_changes_neither_ownership_nor_visibility(integration_db) -> None:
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
        env.assert_private_inventory("p_first")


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
        assert (result.success, result.error) == (False, "INVALID_PARAMS")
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
        env.assert_no_seed("acct_written", "untrusted", "po_written")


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


# --------------------------------------------------------------------------- slice 2


def test_seed_media_buy_stores_the_buy_under_the_targeted_sandbox_account(integration_db) -> None:
    """§ seed_media_buy, and § Seeding semantics: an equivalent re-seed succeeds, a diverging one is refused."""
    fixture = {**_MEDIA_BUY, "packages": [{"package_id": "pkg_1", "budget": 5000}]}
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        first = env.call_impl("seed_media_buy", {"media_buy_id": "mb_seeded", "fixture": fixture})
        again = env.call_impl("seed_media_buy", {"media_buy_id": "mb_seeded", "fixture": fixture})
        diverged = env.call_impl(
            "seed_media_buy", {"media_buy_id": "mb_seeded", "fixture": {**fixture, "status": "paused"}}
        )
        stored = env.media_buy("mb_seeded")
        assert env.media_buy_state("mb_seeded")[1] is not None
    assert (first.success, again.success) == (True, True)
    assert (diverged.success, diverged.error) == (False, "INVALID_PARAMS")
    assert "status" in diverged.error_detail
    assert stored == ("active", env.caller_account_id(True), ["pkg_1"])


@pytest.mark.parametrize(
    "changed",
    [
        {"context": {"buyer_ref": "new"}},
        {"impressions": 123},
        {"catalogs": ["diff"]},
        {"targeting_overlay": {"geo": {"countries": ["US"]}}},
        {"format_ids": [{"id": "video"}]},
        {"bid_price": 5},
        {"paused": True},
        {"start_time": "2026-09-01T00:00:00Z"},
        {"end_time": "2026-09-30T00:00:00Z"},
    ],
)
def test_seeded_package_replays_only_with_the_same_terms(integration_db, changed):
    from src.core.database.repositories.uow import MediaBuyUoW
    from src.core.format_resolver import booked_format_contract

    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        option = {**_PRICING, "pricing_option_id": "opt1"}
        assert env.call_impl(
            "seed_product", {"product_id": "seed_inline", "fixture": {**_PRODUCT, "pricing_options": [option]}}
        ).success
        package = {
            "package_id": "pkg_1",
            "product_id": "seed_inline",
            "pricing_option_id": "opt1",
            "budget": 5000,
            "bid_price": 2,
            "paused": False,
        }
        params = {"media_buy_id": "mb_terms", "fixture": {**_MEDIA_BUY, "packages": [package]}}
        assert env.call_impl("seed_media_buy", params).success
        assert env.call_impl("seed_media_buy", params).success
        package.update(changed)
        replay = env.call_impl("seed_media_buy", params)
        assert (replay.success, replay.error) == (False, "INVALID_PARAMS")
        with MediaBuyUoW(env.identity.tenant_id) as uow:
            assert uow.media_buys is not None
            row = uow.media_buys.get_packages("mb_terms")[0]
            assert row.bid_price == 2
            assert not row.package_config["paused"]
            assert booked_format_contract(row).format_options[0]["format_option_id"] == "video_30s"


def test_seed_media_buy_before_its_product_or_creative_is_refused(integration_db) -> None:
    """§ Seeding semantics: a child seeded before its parent is INVALID_PARAMS, never an auto-created parent."""
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        no_product = env.call_impl(
            "seed_media_buy",
            {"media_buy_id": "mb_orphan", "fixture": {**_MEDIA_BUY, "packages": [{"product_id": "never_seeded"}]}},
        )
        no_creative = env.call_impl(
            "seed_media_buy",
            {
                "media_buy_id": "mb_orphan",
                "fixture": {**_MEDIA_BUY, "packages": [{"creative_assignments": [{"creative_id": "never_seeded"}]}]},
            },
        )
        stored = env.media_buy("mb_orphan")
    assert (no_product.success, no_product.error) == (False, "INVALID_PARAMS")
    assert (no_creative.success, no_creative.error) == (False, "INVALID_PARAMS")
    assert stored is None


def test_seed_creative_uploads_through_the_sync_service_and_sets_its_status(integration_db) -> None:
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        first = env.call_impl("seed_creative", {"creative_id": "c_seeded", "fixture": _CREATIVE})
        again = env.call_impl("seed_creative", {"creative_id": "c_seeded", "fixture": _CREATIVE})
        diverged = env.call_impl(
            "seed_creative", {"creative_id": "c_seeded", "fixture": {**_CREATIVE, "status": "rejected"}}
        )
        status = env.creative_status("c_seeded")
    assert (first.success, again.success) == (True, True), first
    assert (diverged.success, diverged.error) == (False, "INVALID_PARAMS")
    assert status == "approved"


def test_seed_media_buy_keeps_the_fixture_state_and_assignment_terms(integration_db) -> None:
    """The legacy-fallback fixture shape: a stated revision and confirmed_at, and weighted, placed assignments."""
    from datetime import UTC, datetime

    fixture = {
        **_MEDIA_BUY,
        "revision": 1,
        "confirmed_at": "2026-04-01T00:00:00Z",
        "packages": [
            {
                "package_id": "pkg_1",
                "budget": 5000,
                "creative_assignments": [{"creative_id": "c_assigned", "weight": 0, "placement_ids": ["slot_a"]}],
            }
        ],
    }
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        env.call_impl("seed_creative", {"creative_id": "c_assigned", "fixture": _CREATIVE})
        seeded = env.call_impl("seed_media_buy", {"media_buy_id": "mb_legacy", "fixture": fixture})
        again = env.call_impl("seed_media_buy", {"media_buy_id": "mb_legacy", "fixture": fixture})
        reweighted = env.call_impl(
            "seed_media_buy",
            {
                "media_buy_id": "mb_legacy",
                "fixture": {
                    **fixture,
                    "packages": [{**fixture["packages"][0], "creative_assignments": [{"creative_id": "c_assigned"}]}],
                },
            },
        )
        state = env.media_buy_state("mb_legacy")
        assignments = env.assignments("mb_legacy")
    assert (seeded.success, again.success) == (True, True), seeded
    assert (reweighted.success, reweighted.error) == (False, "INVALID_PARAMS")
    assert "creative_assignments" in reweighted.error_detail
    assert state == (1, datetime(2026, 4, 1, tzinfo=UTC))
    assert assignments == [("pkg_1", "c_assigned", 0, ["slot_a"])]


def test_seed_media_buy_with_an_unknown_status_is_invalid_params(integration_db) -> None:
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        result = env.call_impl(
            "seed_media_buy", {"media_buy_id": "mb_bad", "fixture": {**_MEDIA_BUY, "status": "not-a-status"}}
        )
        stored = env.media_buy("mb_bad")
    assert (result.success, result.error) == (False, "INVALID_PARAMS")
    assert stored is None


def test_reseeding_a_creative_with_different_content_is_refused(integration_db) -> None:
    """A dry-run resync of the fixture is what decides: different assets are a diverging fixture."""
    banner = {
        "format_id": {"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250_image"},
        "assets": {
            "banner_image": {
                "asset_type": "image",
                "url": "https://test-assets.adcontextprotocol.org/acme-outdoor/hero-master.jpg",
                "width": 300,
                "height": 250,
            },
            "click_url": {"asset_type": "url", "url": "https://acmeoutdoor.example/"},
        },
    }
    other_click = {**banner["assets"], "click_url": {"asset_type": "url", "url": "https://acmeoutdoor.example/sale"}}
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        first = env.call_impl("seed_creative", {"creative_id": "c_content", "fixture": banner})
        again = env.call_impl("seed_creative", {"creative_id": "c_content", "fixture": banner})
        changed = env.call_impl(
            "seed_creative", {"creative_id": "c_content", "fixture": {**banner, "assets": other_click}}
        )
    assert (first.success, again.success) == (True, True), (first, again)
    assert (changed.success, changed.error) == (False, "INVALID_PARAMS")


def test_force_media_buy_purge_removes_the_buy_and_repeats_cleanly(integration_db) -> None:
    """§ force_media_buy_purge: StateTransitionSuccess, current_state purged, naturally idempotent."""
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        env.call_impl("seed_media_buy", {"media_buy_id": "mb_purge", "fixture": _MEDIA_BUY})
        purged = env.call_impl("force_media_buy_purge", {"media_buy_id": "mb_purge"}, account={"sandbox": True})
        repeated = env.call_impl("force_media_buy_purge", {"media_buy_id": "mb_purge"})
        stored = env.media_buy("mb_purge")
    assert (purged.success, purged.previous_state, purged.current_state) == (True, "active", "purged")
    assert (repeated.success, repeated.current_state) == (True, "purged")
    assert stored is None


def test_a_changed_correlation_does_not_purge_a_media_buy(integration_db) -> None:
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        env.call_impl("seed_media_buy", {"media_buy_id": "mb_first", "fixture": _MEDIA_BUY}, storyboard="first")
        env.call_impl("seed_media_buy", {"media_buy_id": "mb_second", "fixture": _MEDIA_BUY}, storyboard="second")
        first = env.media_buy("mb_first")
        second = env.media_buy("mb_second")
    assert first is not None
    assert second is not None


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


# --------------------------------------------------------------------------- simulate_delivery


def test_simulate_delivery_adds_to_the_report_get_media_buy_delivery_serves(integration_db) -> None:
    """§ simulate_delivery: additive counters, latest reach, and the running totals in the response."""
    fixture = {**_MEDIA_BUY, "packages": [{"package_id": "pkg_1", "budget": 5000}]}
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        env.call_impl("seed_media_buy", {"media_buy_id": "mb_delivering", "fixture": fixture})
        first = env.call_impl(
            "simulate_delivery",
            {
                "media_buy_id": "mb_delivering",
                "impressions": 10000,
                "clicks": 150,
                "reach": 4000,
                "reported_spend": {"amount": 150.0, "currency": "USD"},
            },
        )
        second = env.call_impl(
            "simulate_delivery",
            {"media_buy_id": "mb_delivering", "impressions": 15000, "clicks": 230, "reach": 6000},
        )
        report = env.reported_delivery("mb_delivering")
        served = env._call_delivery_impl(media_buy_ids=["mb_delivering"])
    assert first.success is True, first
    assert second.simulated["impressions"] == 15000
    assert (second.cumulative["impressions"], second.cumulative["clicks"]) == (25000, 380)
    assert second.cumulative["reported_spend"] == {"amount": 150.0, "currency": "USD"}
    assert (report.totals.impressions, report.totals.clicks, report.totals.reach) == (25000, 380, 6000)
    assert [(p.package_id, p.impressions) for p in report.by_package] == [("pkg_1", 25000)]
    totals = served.media_buy_deliveries[0].totals
    assert (totals.impressions, totals.clicks, totals.reach) == (25000, 380, 6000)


def test_simulate_delivery_for_a_buy_the_caller_does_not_hold_is_not_found(integration_db) -> None:
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        result = env.call_impl("simulate_delivery", {"media_buy_id": "never_seeded", "impressions": 1})
        report = env.reported_delivery("never_seeded")
    assert (result.success, result.error) == (False, "NOT_FOUND")
    assert report is None


def test_purging_a_buy_clears_its_simulated_delivery(integration_db) -> None:
    """A buy re-seeded under a purged id starts from no delivery, not the purged buy's totals."""
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        env.call_impl("seed_media_buy", {"media_buy_id": "mb_reused", "fixture": _MEDIA_BUY})
        env.call_impl("simulate_delivery", {"media_buy_id": "mb_reused", "impressions": 100})
        env.call_impl("force_media_buy_purge", {"media_buy_id": "mb_reused"})
        cleared = env.reported_delivery("mb_reused")
        env.call_impl("seed_media_buy", {"media_buy_id": "mb_reused", "fixture": _MEDIA_BUY})
        again = env.call_impl("simulate_delivery", {"media_buy_id": "mb_reused", "impressions": 10})
    assert cleared is None
    assert again.cumulative["impressions"] == 10


@pytest.mark.parametrize("count", [1, 3])
def test_simulated_subcent_spend_survives_repeated_increments(integration_db, count):
    from decimal import Decimal

    fixture = {**_MEDIA_BUY, "packages": [{"package_id": f"pkg_{n}", "budget": 1000} for n in range(count)]}
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        assert env.call_impl("seed_media_buy", {"media_buy_id": "mb_cost", "fixture": fixture}).success
        for expected in ("0.004", "0.008", "0.012"):
            assert env.call_impl(
                "simulate_delivery",
                {"media_buy_id": "mb_cost", "impressions": 5, "reported_spend": {"amount": 0.004, "currency": "USD"}},
            ).success
            report = env.reported_delivery("mb_cost")
            assert len(report.by_package) == count
            assert (
                sum(Decimal(str(p.spend)) for p in report.by_package)
                == Decimal(str(report.totals.spend))
                == Decimal(expected)
            )


def test_simulated_spend_split_across_packages_sums_to_the_total(integration_db) -> None:
    fixture = {**_MEDIA_BUY, "packages": [{"package_id": f"pkg_{n}", "budget": 1000} for n in (1, 2, 3)]}
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        env.call_impl("seed_media_buy", {"media_buy_id": "mb_three", "fixture": fixture})
        env.call_impl(
            "simulate_delivery",
            {"media_buy_id": "mb_three", "impressions": 10, "reported_spend": {"amount": 1.0, "currency": "USD"}},
        )
        report = env.reported_delivery("mb_three")
    assert round(sum(p.spend for p in report.by_package), 2) == 1.0
    assert sum(p.impressions for p in report.by_package) == 10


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


def test_simulated_delivery_filters_dates_and_preserves_package_metrics(integration_db):
    fixture = {**_MEDIA_BUY, "packages": [{"package_id": "pkg_1", "budget": 5000}]}
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        env.call_impl("seed_media_buy", {"media_buy_id": "mb_dates", "fixture": fixture})
        for day, count in (("01", 100), ("15", 200), ("16", 400)):
            response = env.call_impl(
                "simulate_delivery",
                {
                    "media_buy_id": "mb_dates",
                    "delivery_date": f"2026-04-{day}",
                    "impressions": count,
                    "clicks": count // 10,
                    "plays": count // 2,
                    "conversion_value": 0.1,
                    "commissionable_value": 0.1,
                },
            )
            assert response.success, response
        assert response.cumulative["conversion_value"] == response.cumulative["commissionable_value"] == 0.3
        full = env._call_delivery_impl(media_buy_ids=["mb_dates"]).media_buy_deliveries[0]
        filtered = env._call_delivery_impl(
            media_buy_ids=["mb_dates"], start_date="2026-04-15", end_date="2026-04-16"
        ).media_buy_deliveries[0]
        assert full.totals.impressions == 700
        for metrics in (filtered.totals, filtered.by_package[0]):
            assert (metrics.impressions, metrics.clicks, metrics.plays) == (200, 20, 100)


@pytest.mark.parametrize(
    "field,value", [("plays", 123), ("dooh_metrics", {"loop_plays": 5, "screens_used": 1, "screen_time_seconds": 30})]
)
def test_multi_package_simulation_rejects_single_package_metrics(integration_db, field, value):
    fixture = {**_MEDIA_BUY, "packages": [{"package_id": f"pkg_{i}", "budget": 1000} for i in (1, 2)]}
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        env.call_impl("seed_media_buy", {"media_buy_id": "mb_multi", "fixture": fixture})
        result = env.call_impl("simulate_delivery", {"media_buy_id": "mb_multi", field: value})
        assert env.reported_delivery("mb_multi") is None
        assert (result.success, result.error) == (False, "INVALID_PARAMS")


@pytest.mark.parametrize(
    "assignment", ["bad", {"creative_id": "c", "weight": None}, {"creative_id": "c", "weight": "bad"}]
)
def test_invalid_assignment_never_creates_a_buy(integration_db, assignment):
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        fixture = {**_MEDIA_BUY, "packages": [{"creative_assignments": [assignment]}]}
        result = env.call_impl("seed_media_buy", {"media_buy_id": "mb_bad_assignment", "fixture": fixture})
        assert (result.success, result.error) == (False, "INVALID_PARAMS")
        assert env.media_buy("mb_bad_assignment") is None


def test_non_default_creative_needs_its_own_assets(integration_db):
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        result = env.call_impl(
            "seed_creative",
            {
                "creative_id": "video_without_assets",
                "fixture": {"format_id": {"id": "video_30s", "agent_url": "https://example.org"}},
            },
        )
        assert (result.success, result.error) == (False, "INVALID_PARAMS")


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


@pytest.mark.parametrize(
    "field,value",
    [
        ("delivery_type", "zzz"),
        ("channels", ["unknown_channel"]),
        ("pricing_options", [1]),
        ("pricing_options", [{"pricing_option_id": "x", **_PRICING, "parameters": [1]}]),
        ("pricing_options", [{"pricing_option_id": "x", "pricing_model": "cpm", "currency": "USD"}]),
        ("pricing_options", [{"pricing_option_id": "x", **_PRICING}] * 2),
    ],
)
def test_malformed_product_seed_is_atomic(integration_db, field, value):
    from src.core.database.models import Product

    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        result = env.call_impl("seed_product", {"product_id": "bad", "fixture": {**_PRODUCT, field: value}})
        assert (result.success, result.error) == (False, "INVALID_PARAMS"), result
        assert not env.query(Product, product_id="bad")


@pytest.mark.parametrize("change", [{"status": "unknown"}, {"brand": {"domain": "NOT A DOMAIN"}}, {"sandbox": "false"}])
def test_malformed_account_seed_is_atomic(integration_db, change):
    from src.core.database.models import Account

    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        result = env.call_impl("seed_account", {"account_id": "bad", "fixture": {**_SANDBOX_ACCOUNT, **change}})
        assert (result.success, result.error) == (False, "INVALID_PARAMS"), result
        assert not env.query(Account, account_id="bad")


def test_unheld_sandbox_cannot_be_claimed_by_natural_key(integration_db):
    from tests.factories import PrincipalFactory
    from tests.factories.account import seed_default_account

    with ComplyTestControllerEnv() as env:
        tenant = env.setup_caller()
        other = PrincipalFactory(tenant=tenant, principal_id="other_buyer")
        seed_default_account(
            tenant.tenant_id,
            other.principal_id,
            account_id="private",
            natural_key=("acmeoutdoor.example", "pinnacle-agency.example", True),
        )
        result = env.call_impl("seed_account", {"account_id": "alias", "fixture": _SANDBOX_ACCOUNT})
        assert (result.success, result.error) == (False, "NOT_FOUND")
        assert "private" not in result.error_detail
        assert "private" not in env.accessible_account_ids()


def test_account_seed_compares_unmapped_terms(integration_db):
    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        params = {"account_id": "terms", "fixture": {**_SANDBOX_ACCOUNT, "payment_terms": "net_30"}}
        assert env.call_impl("seed_account", params).success
        params["fixture"]["payment_terms"] = "net_60"
        result = env.call_impl("seed_account", params)
        assert (result.success, result.error) == (False, "INVALID_PARAMS")
        assert "payment_terms" in result.error_detail


@pytest.mark.parametrize("inline", [True, False])
def test_price_seed_compares_unmapped_adjustments(integration_db, inline):
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        price = {**_PRICING, "eligible_adjustments": ["fee"]}
        fixture = {**_PRODUCT, "pricing_options": [dict(price, pricing_option_id="cpm")]} if inline else _PRODUCT
        assert env.call_impl("seed_product", {"product_id": "p", "fixture": fixture}).success
        params = {"product_id": "p", "pricing_option_id": "cpm", "fixture": price}
        assert env.call_impl("seed_pricing_option", params).success
        params["fixture"]["eligible_adjustments"] = ["discount"]
        result = env.call_impl("seed_pricing_option", params)
        assert (result.success, result.error) == (False, "INVALID_PARAMS")
        assert "eligible_adjustments" in result.error_detail


def test_duplicate_product_writes_confirm_the_committed_winner(integration_db):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from src.compliance_testing.seeding import seed_product
    from src.core.resolved_identity import identity_of

    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        env._commit_factory_data()
        identity = identity_of(env.tenant_id, env.principal_id, env.caller_account_id(True))
        ready = Barrier(2)

        def write():
            ready.wait(timeout=15)
            return seed_product(identity, "simultaneous", _PRODUCT).created

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(write) for _ in range(2)]
            assert sorted(result.result(timeout=30) for result in futures) == [False, True]


def test_unexpected_database_error_does_not_expose_sql(integration_db, monkeypatch):
    from sqlalchemy.exc import OperationalError

    from src.core.database.database_session import reset_health_state
    from src.core.database.repositories.product import ProductRepository

    def broken(*args):
        raise OperationalError("INSERT INTO products", {"token": "sensitive"}, RuntimeError("database unavailable"))

    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        monkeypatch.setattr(ProductRepository, "create", broken)
        try:
            result = env.call_impl("seed_product", {"product_id": "broken", "fixture": _PRODUCT})
        finally:
            reset_health_state()
        assert (result.success, result.error) == (False, "INTERNAL_ERROR")
        assert "INSERT" not in result.error_detail and "sensitive" not in result.error_detail


def test_sandbox_seed_cannot_change_public_formats_channels_or_live_provenance(integration_db):
    from src.core.database.repositories.uow import CreativeUoW, ProductUoW

    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        policy = {
            "provenance_required": True,
            "co_branding": "optional",
            "landing_page": "any",
            "templates_available": False,
        }
        fixture = {**_PRODUCT, "channels": ["podcast"], "creative_policy": policy}
        seeded = env.call_impl("seed_product", {"product_id": "private", "fixture": fixture})
        assert seeded.success, seeded
        with ProductUoW(env.tenant_id) as uow:
            assert "private" not in {p.product_id for p in uow.products.list_public()}
        with CreativeUoW(env.tenant_id) as uow:
            assert uow.creatives.get_provenance_policies(sandbox_principal_id=env.principal_id) == [policy]
            assert uow.creatives.get_provenance_policies() == []
            assert uow.creatives.get_provenance_policies(sandbox_principal_id="other") == []


@pytest.mark.parametrize("status", ["active", "suspended", "payment_required", "closed"])
def test_implicit_task_account_requires_exactly_one_grant(integration_db, status):
    from src.core.database.repositories.uow import AccountUoW, WorkflowUoW
    from tests.factories import ContextFactory, WorkflowStepFactory

    with ComplyTestControllerEnv() as env:
        tenant = env.setup_caller()
        principal = env.ensure_principal(tenant, principal_id=env.principal_id)
        account_id = env.caller_account_id(True)
        scoped = WorkflowStepFactory(context=ContextFactory(principal=principal, account_id=account_id)).step_id
        legacy = WorkflowStepFactory(context=ContextFactory(principal=principal, account_id=None)).step_id
        with AccountUoW(env.tenant_id) as uow:
            uow.accounts.update_status(account_id, status)

        def check(account, expected):
            with WorkflowUoW(env.tenant_id) as uow:
                args = {"principal_id": env.principal_id, "account_id": account}
                assert uow.workflows.count_by_tenant(**args) == len(expected)
                assert {step.step_id for step in uow.workflows.list_by_tenant(**args)} == expected
                for task in (scoped, legacy):
                    assert (uow.workflows.buyer_task(task, **args) is not None) == (task in expected)

        check(None, {scoped, legacy})
        env.setup_caller(sandbox=False)
        check(None, {legacy})
        check(env.caller_account_id(False), set())
        check(account_id, {scoped})


def test_storyboard_product_fixtures_temporarily_hide_generic_catalogue(integration_db):
    from src.core.database.models import Product
    from tests.factories import ProductFactory
    from tests.storyboard.catalog import reset_products

    with ComplyTestControllerEnv() as env:
        tenant = _authorized_tenant(env)
        ProductFactory(tenant=tenant, product_id="generic", allowed_principal_ids=None)
        ProductFactory(tenant=tenant, product_id="restricted", allowed_principal_ids=["other"])
        reset_products(env.tenant_id, env.principal_id, seeded=True)
        assert env.get_one(Product, product_id="generic").allowed_principal_ids
        reset_products(env.tenant_id, env.principal_id)
        assert env.get_one(Product, product_id="generic").allowed_principal_ids is None
        assert env.get_one(Product, product_id="restricted").allowed_principal_ids == ["other"]


def test_overlong_product_id_refused_before_insert(integration_db):
    with ComplyTestControllerEnv() as env:
        _authorized_tenant(env)
        result = env.call_impl("seed_product", {"product_id": "p" * 101, "fixture": _PRODUCT})
        assert (result.success, result.error) == (False, "INVALID_PARAMS")
        assert "product_id" in result.error_detail
