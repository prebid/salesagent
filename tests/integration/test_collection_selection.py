"""Committed selectors survive persistence. Refused scopes create no buy."""

from datetime import UTC, datetime, timedelta

import pytest

from src.core.database.models import MediaBuy, MediaPackage
from src.core.exceptions import AdcpFailure
from tests.harness.media_buy_create import MediaBuyCreateEnv
from tests.harness.transport import Transport

pytestmark = pytest.mark.requires_db


def selectors(ids):
    return [{"publisher_domain": "owner.example", "collection_ids": ids}]


@pytest.mark.parametrize(
    "allowed,selection,expected",
    [
        (True, {"mode": "selected", "collections": selectors(["retro"])}, ["retro"]),
        (True, {"mode": "default"}, ["retro", "classic"]),
        (False, {"mode": "selected", "collections": selectors(["retro", "classic"])}, ["retro", "classic"]),
        (False, {"mode": "selected", "collections": selectors(["retro"])}, "UNSUPPORTED_FEATURE"),
        (True, {"mode": "selected", "collections": selectors(["foreign"])}, "REFERENCE_NOT_FOUND"),
        (False, {"mode": "default"}, ["retro", "classic"]),
    ],
)
def test_collection_selection(integration_db, allowed, selection, expected):
    with MediaBuyCreateEnv(ad_server="mock") as env:
        _, _, source, _ = env.setup_media_buy_data()
        source.collections = selectors(["retro", "classic"])
        source.collection_targeting_allowed = allowed
        env.get_session().commit()
        start = datetime.now(UTC) + timedelta(days=1)

        def book():
            return env.call_impl(
                brand={"domain": "example.com"},
                packages=[
                    {
                        "product_id": source.product_id,
                        "budget": 2000,
                        "pricing_option_id": "cpm_usd_fixed",
                        "targeting_overlay": {"collection_selection": selection},
                    }
                ],
                start_time=start,
                end_time=start + timedelta(days=7),
            )

        if isinstance(expected, str):
            with pytest.raises(AdcpFailure) as error:
                book()
            assert error.value.response.adcp_error.code == expected
            assert not env.query(MediaBuy, tenant_id=env.tenant_id)
            return
        (package,) = book().packages
        assert package.targeting_overlay.collection_selection.mode == "selected"
        assert package.targeting_overlay.collection_selection.collections[0].collection_ids == expected
        row = env.get_one(MediaPackage, package_id=package.package_id)
        assert row.package_config["targeting_overlay"]["collection_selection"] == {
            "mode": "selected",
            "collections": selectors(expected),
        }


@pytest.mark.parametrize("allowed", [True, False])
@pytest.mark.parametrize("transport", [None, Transport.MCP, Transport.REST, Transport.A2A])
def test_list_update_is_atomic_and_never_stores_credentials(integration_db, monkeypatch, allowed, transport):
    from copy import deepcopy
    from unittest.mock import AsyncMock

    from fastmcp.client.client import CallToolResult

    from src.core.database.repositories.account_serialization import account_from_row
    from src.core.exceptions import AdCPCapabilityNotSupportedError
    from src.core.schemas import UpdateMediaBuyRequest
    from tests.factories import MediaBuyFactory, MediaPackageFactory
    from tests.factories.principal import PrincipalFactory
    from tests.harness.media_buy_dual import MediaBuyDualEnv

    with MediaBuyDualEnv(ad_server="mock") as env:
        tenant, principal = env.setup_default_data(human_review_required=False)
        product, _ = env.setup_product_chain(tenant)
        product.collections = selectors(["classic", "retro"])
        product.collection_targeting_allowed = allowed
        buy = MediaBuyFactory(tenant=tenant, principal=principal, media_buy_id="test-buy")
        original = {
            "package_id": "pkg",
            "product_id": product.product_id,
            "targeting_overlay": {"geo_countries": ["US"]},
        }
        package = MediaPackageFactory(media_buy=buy, package_id="pkg", package_config=original)
        original = deepcopy(package.package_config)

        async def resolve(**kwargs):
            key = kwargs["arguments"]["list_id"]
            members = [("owner.example", "classic")]
            if key == "programs":
                members.extend([("owner.example", "retro"), ("different.example", "retro")])
            return CallToolResult(
                content=[],
                meta=None,
                structured_content={
                    "list": {"list_id": key, "name": key},
                    "collections": [
                        {"name": name, "publisher_domain": domain, "collection_id": name} for domain, name in members
                    ],
                },
            )

        resolver = AsyncMock(side_effect=resolve)
        monkeypatch.setattr("src.core.collection_list_resolver.call_mcp_tool", resolver)
        account = account_from_row(env.setup_default_account())
        ref = {"agent_url": "https://gov.example/mcp", "list_id": "programs", "auth_token": "private-credential"}
        req = UpdateMediaBuyRequest(
            account={"account_id": account.account_id},
            idempotency_key="test-idem-key-0001",
            media_buy_id="test-buy",
            packages=[
                {
                    "package_id": "pkg",
                    "targeting_overlay": {
                        "collection_list": ref,
                        "collection_list_exclude": {**ref, "list_id": "avoid"},
                    },
                }
            ],
        )
        identity = PrincipalFactory.make_account_identity(env.identity, account)
        if transport is not None:
            result = env.call_via(transport, req=req)
            if allowed:
                assert not result.is_error, result.payload
                assert "private-credential" not in str(result.payload)
            else:
                result.assert_wire_error("UNSUPPORTED_FEATURE", recovery="correctable")
        elif allowed:
            env.call_impl(identity=identity, req=req)
        else:
            with pytest.raises((AdCPCapabilityNotSupportedError, AdcpFailure)):
                env.call_impl(identity=identity, req=req)
        assert resolver.await_count == (2 if allowed else 0)
        env.get_session().expire_all()
        stored = env.get_one(MediaPackage, package_id="pkg").package_config
        assert "private-credential" not in str(stored)
        assert "private-credential" not in str([step.request_data for step in env.get_workflow_steps()])
        assert stored["targeting_overlay"]["geo_countries"] == ["US"]
        if allowed:
            assert stored["targeting_overlay"]["collection_selection"] == {
                "mode": "selected",
                "collections": selectors(["retro"]),
            }
        else:
            assert stored == original
