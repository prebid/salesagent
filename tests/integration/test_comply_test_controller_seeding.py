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


def _authorized_tenant(env: ComplyTestControllerEnv):
    from tests.factories.publisher import authorize_properties

    tenant = env.setup_caller()
    authorize_properties(tenant, "outdoormagazine.example", [("outdoormagazine_example", ())])
    return tenant


def test_list_scenarios_names_exactly_what_is_implemented(integration_db) -> None:
    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        result = env.call_impl("list_scenarios")
    assert result.success is True
    assert result.scenarios == ["seed_account", "seed_product", "seed_pricing_option"]


def test_unknown_scenario_is_a_coverage_gap_not_a_schema_error(integration_db) -> None:
    with ComplyTestControllerEnv() as env:
        env.setup_caller()
        result = env.call_impl("force_media_buy_status", {"media_buy_id": "mb_1", "status": "active"})
    assert (result.success, result.error) == (False, "UNKNOWN_SCENARIO")


@pytest.mark.parametrize("scenario", ["list_scenarios", "seed_product", "force_creative_status"])
def test_a_caller_holding_only_live_accounts_is_refused_before_any_scenario(integration_db, scenario: str) -> None:
    """comply-controller-mode-gate.yaml: FORBIDDEN before dispatch, for known and unknown scenarios alike."""
    with ComplyTestControllerEnv() as env:
        env.setup_caller(sandbox=False)
        result = env.call_impl(scenario, {"product_id": "p1", "creative_id": "c1", "status": "approved"})
    assert (result.success, result.error) == (False, "FORBIDDEN")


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
