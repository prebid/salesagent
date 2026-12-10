"""Native held-creative identity preservation through actual SOAP observations.

These are internal vendor receipt compatibility contracts: a legacy receipt has
no recorded size, and a revised receipt marks the held object outdated. Neither
is a wire shape. Public assignment/review behavior remains the existing UC006
BDD; only the external GAM SDK is replaced here.
"""

from io import BytesIO
from zipfile import ZipFile

import pytest

from src.core.adapter_types import AssignmentToTraffic, CreativeTrafficFailure, CreativeTrafficSuccess, PlanRefusal
from src.core.exceptions import AdCPRateLimitError
from src.core.traffic_carrier import Html5BundleRepresentation, MediaRepresentation, TagUrlRepresentation
from tests.harness.gam_native import NativeGamEnv
from tests.helpers.gam_client import gam_fault, gam_tag_asset

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


def _bundle_bytes(content):
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("index.html", f"<html>{content}</html>")
    return stream.getvalue()


def _book_and_traffic(env, representation=None, *, with_sibling=False):
    env.arrange()
    buy = env.display_buy()
    if with_sibling:
        [first] = buy.packages
        buy = buy.model_copy(
            update={
                "packages": (first, first.model_copy(update={"package_id": first.package_id + "-sibling"})),
            }
        )
    placed = env.adapter.execute(env.adapter.plan(buy))
    package_id = buy.packages[-1].package_id
    creative = gam_tag_asset("native-banner", size=(300, 250))
    if isinstance(representation, MediaRepresentation):
        creative = creative.model_copy(
            update={
                "format_kind": "image",
                "representation": representation,
                "clickthrough_url": "https://prebid.org/landing",
            }
        )
    elif representation is not None:
        creative = creative.model_copy(update={"format_kind": "html5", "representation": representation})
    assignment = AssignmentToTraffic(package_id=package_id, creative=creative)
    plan = env.adapter.plan_creatives(placed, [assignment])
    assert not isinstance(plan, PlanRefusal), plan
    [result] = env.adapter.execute_creatives(plan)
    assert isinstance(result.outcome, CreativeTrafficSuccess), result.outcome
    return placed, assignment, result.outcome.platform_creatives


def test_unreceipted_upload_cannot_adopt_another_orders_creative(integration_db):
    with NativeGamEnv() as env:
        first_order, assignment, first_platforms = _book_and_traffic(env)
        second_buy = env.display_buy().model_copy(update={"media_buy_id": "another-buy"})
        second_order = env.adapter.execute(env.adapter.plan(second_buy))
        assert second_order.order_id != first_order.order_id
        plan = env.adapter.plan_creatives(second_order, [assignment])
        assert not isinstance(plan, PlanRefusal), plan
        [second] = env.adapter.execute_creatives(plan)
        assert isinstance(second.outcome, CreativeTrafficSuccess), second.outcome
        assert second.outcome.platform_creatives != first_platforms
        assert env.adapter.execute_creatives(plan) == [second]


def test_legacy_platform_receipt_reads_actual_size_and_reuses_vendor_creative(integration_db):
    with NativeGamEnv() as env:
        placed, assignment, platforms = _book_and_traffic(env)
        [held] = env.client.created_objects[("CreativeService", "createCreatives")]
        env.client.GetService("CreativeService").updateCreatives(
            [
                {**held, "name": "Historical banner before content-hash names"},
            ]
        )
        legacy = tuple(platform.model_copy(update={"size": None}) for platform in platforms)
        assignment = assignment.model_copy(update={"platform_creatives": legacy})
        plan = env.adapter.plan_creatives(placed, [assignment])
        assert not isinstance(plan, PlanRefusal), plan
        [result] = env.adapter.execute_creatives(plan)
        assert isinstance(result.outcome, CreativeTrafficSuccess), result.outcome
        assert result.outcome.platform_creatives == platforms
        assert len(env.client.created_objects[("CreativeService", "createCreatives")]) == 1


@pytest.mark.parametrize("kind", ["tag", "html5"])
def test_changed_same_size_creative_updates_held_identity_and_replay_writes_nothing(integration_db, kind):
    with NativeGamEnv() as env:
        initial = (
            None
            if kind == "tag"
            else Html5BundleRepresentation(
                url="https://ads.example.com/banner.zip",
                bundle=_bundle_bytes("first"),
            )
        )
        placed, assignment, platforms = _book_and_traffic(env, initial)
        changed = (
            TagUrlRepresentation(url="https://ads.example.com/revised.js")
            if kind == "tag"
            else (Html5BundleRepresentation(url="https://ads.example.com/banner.zip", bundle=_bundle_bytes("revised")))
        )
        revised = assignment.creative.model_copy(update={"representation": changed, "requires_upload": True})
        assignment = assignment.model_copy(
            update={
                "creative": revised,
                "platform_creatives": tuple(platform.model_copy(update={"outdated": True}) for platform in platforms),
            }
        )
        plan = env.adapter.plan_creatives(placed, [assignment])
        assert not isinstance(plan, PlanRefusal), plan
        [result] = env.adapter.execute_creatives(plan)
        assert isinstance(result.outcome, CreativeTrafficSuccess), result.outcome
        assert result.outcome.platform_creatives == platforms
        [held] = env.client.created_objects[("CreativeService", "createCreatives")]
        if kind == "tag":
            assert "https://ads.example.com/revised.js" in held["snippet"]
        else:
            assert held["html5Asset"]["assetByteArray"] == changed.bundle
        service = env.client.GetService("CreativeService")
        assert service.updateCreatives.call_count == 1
        [replayed] = env.adapter.execute_creatives(plan)
        assert replayed == result
        assert service.updateCreatives.call_count == 1


def test_historical_null_slot_receipt_reads_booked_line_sizes_without_recreating_creative(integration_db):
    with NativeGamEnv() as env:
        placed, assignment, platforms = _book_and_traffic(env)
        historical = placed.model_copy(update={"line_item_creative_sizes": None})
        assignment = assignment.model_copy(update={"platform_creatives": platforms})
        plan = env.adapter.plan_creatives(historical, [assignment])
        assert not isinstance(plan, PlanRefusal), plan
        [result] = env.adapter.execute_creatives(plan)
        assert isinstance(result.outcome, CreativeTrafficSuccess), result.outcome
        assert result.outcome.platform_creatives == platforms
        assert len(env.client.created_objects[("CreativeService", "createCreatives")]) == 1


def test_known_empty_slot_receipt_stays_a_refusal_despite_vendor_placeholders(integration_db):
    with NativeGamEnv() as env:
        placed, assignment, _platforms = _book_and_traffic(env)
        known_empty = placed.model_copy(
            update={
                "line_item_creative_sizes": {identity: () for ids in placed.line_items.values() for identity in ids},
            }
        )
        plan = env.adapter.plan_creatives(known_empty, [assignment])
        assert isinstance(plan, PlanRefusal)
        assert {problem.code for problem in plan.problems} == {"CONFIGURATION_ERROR"}
        assert len(env.client.created_objects[("CreativeService", "createCreatives")]) == 1


def test_failed_assignment_restores_before_a_later_sibling_reapplies_the_revision(integration_db):
    """A private execution-journal companion to the public wire refusal/rollback control."""
    with NativeGamEnv() as env:
        placed, assignment, platforms = _book_and_traffic(env, with_sibling=True)
        failed_package = next(package for package in placed.line_items if package != assignment.package_id)
        [failed_line] = placed.line_items[failed_package]
        env.client.refused_line_items[failed_line] = "QuotaError.EXCEEDED_QUOTA"
        revised = assignment.model_copy(
            update={
                "creative": assignment.creative.model_copy(
                    update={
                        "representation": TagUrlRepresentation(url="https://ads.example.com/revised.js"),
                        "requires_upload": True,
                    }
                ),
                "platform_creatives": tuple(platform.model_copy(update={"outdated": True}) for platform in platforms),
            }
        )
        plan = env.adapter.plan_creatives(placed, [revised.model_copy(update={"package_id": failed_package}), revised])
        assert not isinstance(plan, PlanRefusal), plan
        failed, successful = env.adapter.execute_creatives(plan)
        assert failed.package_id == failed_package and not isinstance(failed.outcome, CreativeTrafficSuccess)
        assert successful.package_id == assignment.package_id and isinstance(successful.outcome, CreativeTrafficSuccess)
        assert successful.outcome.platform_creatives == platforms
        [held] = env.client.created_objects[("CreativeService", "createCreatives")]
        assert held["id"] == int(platforms[0].platform_creative_id)
        assert held["snippet"] == '<script src="https://ads.example.com/revised.js"></script>'
        writes = env.client.GetService("CreativeService").updateCreatives.call_args_list
        assert [(str(call.args[0][0]["id"]), call.args[0][0]["snippet"]) for call in writes] == [
            (platforms[0].platform_creative_id, '<script src="https://ads.example.com/revised.js"></script>'),
            (platforms[0].platform_creative_id, '<script src="https://ads.example.com/native-banner.js"></script>'),
            (platforms[0].platform_creative_id, '<script src="https://ads.example.com/revised.js"></script>'),
        ]
        [association] = env.client.created_objects[
            ("LineItemCreativeAssociationService", "createLineItemCreativeAssociations")
        ]
        assert str(association["lineItemId"]) == placed.line_items[assignment.package_id][0]
        assert str(association["creativeId"]) == platforms[0].platform_creative_id


def test_rate_limited_association_restores_the_held_image_on_a_fresh_soap_read(integration_db):
    with NativeGamEnv() as env:
        original = MediaRepresentation(asset_type="image", url="https://example.com/banner.png")
        placed, assignment, platforms = _book_and_traffic(env, original)
        updated = original.model_copy(update={"url": "https://example.com/banner-v2.png"})
        revised = assignment.model_copy(
            update={
                "creative": assignment.creative.model_copy(update={"representation": updated, "requires_upload": True}),
                "platform_creatives": tuple(platform.model_copy(update={"outdated": True}) for platform in platforms),
            }
        )
        plan = env.adapter.plan_creatives(placed, [revised])
        assert not isinstance(plan, PlanRefusal), plan
        associations = env.client.GetService("LineItemCreativeAssociationService")
        associations.getLineItemCreativeAssociationsByStatement.side_effect = gam_fault("QuotaError.EXCEEDED_QUOTA")
        [reply] = env.adapter.execute_creatives(plan)
        assert isinstance(reply.outcome, CreativeTrafficFailure)
        assert isinstance(reply.outcome.error, AdCPRateLimitError), reply.outcome.error
        [held] = env.client.created_objects[("CreativeService", "createCreatives")]
        assert str(held["id"]) == platforms[0].platform_creative_id
        writes = env.client.GetService("CreativeService").updateCreatives.call_args_list
        assert [call.args[0][0]["imageUrl"] for call in writes] == [updated.url, original.url]
        assert held["imageUrl"] == original.url
        assert held["destinationUrl"] == "https://prebid.org/landing"
        assert (held["size"]["width"], held["size"]["height"]) == (300, 250)
