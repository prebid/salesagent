"""The native GAM traffic receipt carries the seller concept (#1506).

Concept metadata has no buyer protocol writer. This internal adapter contract
reads the real native receipt and independent SOAP-held creative/association.
Only Google's SOAP service is replaced. Public refusals remain BDD obligations.
"""

import pytest

from src.core.adapter_types import AssignmentToTraffic, CreativeTrafficSuccess, PlanRefusal
from tests.harness.gam_native import NativeGamEnv
from tests.helpers.gam_client import gam_tag_asset

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


def test_approved_creative_carries_seller_side_concept_from_order(integration_db):
    with NativeGamEnv() as env:
        env.arrange()
        placed = env.adapter.execute(env.adapter.plan(env.display_buy(size=(970, 250))))
        creative = gam_tag_asset("cr-concept", size=(970, 250))
        plan = env.adapter.plan_creatives(placed, [AssignmentToTraffic(package_id="pkg_001", creative=creative)])
        assert not isinstance(plan, PlanRefusal), plan
        [result] = env.adapter.execute_creatives(plan)
        assert result.package_id == "pkg_001"
        assert result.creative_id == "cr-concept"
        assert isinstance(result.outcome, CreativeTrafficSuccess)
        assert result.outcome.concept_id == f"gam-order-{placed.order_id}"
        assert result.outcome.concept_name == f"GAM Order {placed.order_id}"
        assert result.outcome.concept_source == "gam_order"
        [association] = env.client.created_objects[
            ("LineItemCreativeAssociationService", "createLineItemCreativeAssociations")
        ]
        assert str(association["lineItemId"]) == placed.line_items["pkg_001"][0]


def test_failed_creative_carries_no_concept_enrichment(integration_db):
    with NativeGamEnv() as env:
        env.arrange()
        placed = env.adapter.execute(env.adapter.plan(env.display_buy(size=(728, 90))))
        creative = gam_tag_asset("cr-misfit", size=(970, 250))
        plan = env.adapter.plan_creatives(placed, [AssignmentToTraffic(package_id="pkg_001", creative=creative)])
        assert isinstance(plan, PlanRefusal)
        assert {problem.subject_id for problem in plan.problems} == {"cr-misfit"}
        assert env.client.created_objects.get(("CreativeService", "createCreatives"), []) == []
        assert (
            env.client.created_objects.get(
                ("LineItemCreativeAssociationService", "createLineItemCreativeAssociations"), []
            )
            == []
        )


@pytest.fixture
def booked_routes(integration_db):
    from tests.factories import ProductFactory, TenantFactory

    with NativeGamEnv() as env:
        env.arrange()
        product = ProductFactory(
            tenant=TenantFactory(),
            implementation_config={
                "targeted_ad_unit_ids": ["4000001"],
                "creative_placeholders": [{"width": 300, "height": 250}],
                "placement_targeting": [
                    {"placement_id": "homepage_atf", "targeting_name": "homepage-above-fold", "targeting": {}},
                    {"placement_id": "sidebar", "targeting_name": "sidebar-targeting", "targeting": {}},
                ],
            },
        )
        buy = env.buy_for_product(product)
        [package] = buy.packages
        other = package.model_copy(update={"package_id": "other", "name": "Other package"})
        placed = env.adapter.execute(env.adapter.plan(buy.model_copy(update={"packages": (package, other)})))
        yield (
            env,
            placed.model_copy(update={"product_configs": {p.package_id: p.product_config for p in (package, other)}}),
        )


def _assignment(package_id, creative_id, *, weight=None, refs=()):
    from adcp.types import PlacementReference

    return AssignmentToTraffic(
        package_id=package_id,
        creative=gam_tag_asset(creative_id, size=(300, 250)),
        weight=weight,
        placement_refs=tuple(PlacementReference(placement_id=ref) for ref in refs),
    )


@pytest.mark.parametrize("weights", [(None, None), (70, 30), (50, 50), (100,)])
def test_rotation_and_associations_apply_only_to_the_booked_package(booked_routes, weights):
    env, placed = booked_routes
    terms = [_assignment("other", f"cr-{i}", weight=weight) for i, weight in enumerate(weights)]
    plan = env.adapter.plan_creatives(placed, terms)
    assert not isinstance(plan, PlanRefusal), plan
    results = env.adapter.execute_creatives(plan)
    assert len(results) == len(terms)
    assert all(isinstance(result.outcome, CreativeTrafficSuccess) for result in results)
    lines = {str(line["id"]): line for line in env.client.created_objects[("LineItemService", "createLineItems")]}
    [selected] = placed.line_items["other"]
    [untouched] = placed.line_items["pkg_001"]
    assert lines[untouched]["creativeRotationType"] == "EVEN"
    assert lines[selected]["creativeRotationType"] == ("EVEN" if weights[0] is None else "MANUAL")
    associations = env.client.created_objects[
        ("LineItemCreativeAssociationService", "createLineItemCreativeAssociations")
    ]
    assert [(str(row["lineItemId"]), row.get("manualCreativeRotationWeight")) for row in associations] == [
        (selected, weight) for weight in weights
    ]
    assert all("targetingName" not in row for row in associations)


def test_assignment_maps_the_bought_placement_to_its_gam_targeting_name(booked_routes):
    env, placed = booked_routes
    assignments = [
        _assignment("other", "cr-homepage", refs=("homepage_atf",)),
        _assignment("other", "cr-sidebar", refs=("sidebar",)),
    ]
    plan = env.adapter.plan_creatives(placed, assignments)
    assert not isinstance(plan, PlanRefusal), plan
    results = env.adapter.execute_creatives(plan)
    assert {result.creative_id for result in results} == {"cr-homepage", "cr-sidebar"}
    assert all(isinstance(result.outcome, CreativeTrafficSuccess) for result in results)
    associations = env.client.created_objects[
        ("LineItemCreativeAssociationService", "createLineItemCreativeAssociations")
    ]
    assert len(associations) == 2
    assert {str(row["lineItemId"]) for row in associations} == {placed.line_items["other"][0]}
    targeting_by_creative = {str(row["creativeId"]): row["targetingName"] for row in associations}
    assert {
        result.creative_id: targeting_by_creative[result.outcome.platform_creatives[0].platform_creative_id]
        for result in results
    } == {"cr-homepage": "homepage-above-fold", "cr-sidebar": "sidebar-targeting"}


@pytest.mark.parametrize(
    ("package", "refs", "expected_code"),
    [
        ("other", ("unknown",), "UNSUPPORTED_FEATURE"),
        ("other", ("homepage_atf", "sidebar"), "UNSUPPORTED_FEATURE"),
        ("unbooked", (), "PACKAGE_NOT_FOUND"),
    ],
)
def test_unroutable_assignment_writes_no_creative_or_association(booked_routes, package, refs, expected_code):
    env, placed = booked_routes
    refused = env.adapter.plan_creatives(placed, [_assignment(package, "cr-route", refs=refs)])
    assert isinstance(refused, PlanRefusal)
    assert [(problem.code, problem.package_id) for problem in refused.problems] == [(expected_code, package)]
    assert not env.client.created_objects.get(("CreativeService", "createCreatives"))
    assert not env.client.created_objects.get(
        ("LineItemCreativeAssociationService", "createLineItemCreativeAssociations")
    )
