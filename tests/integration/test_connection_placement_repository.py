"""Connection and placement persistence contracts, below the transport boundary."""

from collections.abc import Mapping

import pytest
from sqlalchemy.exc import MultipleResultsFound, NoResultFound

from src.adapters.mock_ad_server import MockProductConfig
from src.core.adapter_types import ConnectionConfig, Placement
from src.core.database.repositories.connection import ConnectionRepository
from src.core.database.repositories.placement import PlacementRepository
from tests.factories import (
    AdapterConfigFactory,
    MediaBuyFactory,
    TenantFactory,
)
from tests.factories.media_buy import FIXTURE_PRODUCT_ID
from tests.harness._base import BareIntegrationEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


class _Config(ConnectionConfig):
    network: str
    stored_token: str | None = None


def _decode(key: str, document: Mapping[str, object], legacy: Mapping[str, object]) -> tuple[str, ConnectionConfig]:
    return key, _Config(network=str(document["network"]), stored_token=legacy["gam_refresh_token"])


def test_snapshot_is_detached_and_reads_stored_credentials_without_decryption(integration_db):
    with BareIntegrationEnv() as env:
        tenant = TenantFactory()
        row = AdapterConfigFactory(
            tenant=tenant,
            config_json={"network": "123"},
            _gam_refresh_token="deliberately-not-valid-ciphertext",
        )
        connection_id = row.connection_id
        snapshot = ConnectionRepository(env.get_session(), tenant.tenant_id).get_snapshot(
            connection_id, decode_config=_decode
        )
        row.config_json = {"network": "changed"}
        env.get_session().commit()
    assert snapshot.connection_id == connection_id
    assert snapshot.config == _Config(network="123", stored_token="deliberately-not-valid-ciphertext")


def test_multiple_connections_are_explicit_and_legacy_selection_refuses(integration_db):
    from src.core.database.repositories.adapter_config import AdapterConfigRepository

    with BareIntegrationEnv() as env:
        tenant = TenantFactory()
        first = AdapterConfigFactory(tenant=tenant, config_json={"network": "one"})
        second = AdapterConfigFactory(tenant=tenant, config_json={"network": "two"})
        assert first.connection_id != second.connection_id
        repo = ConnectionRepository(env.get_session(), tenant.tenant_id)
        assert repo.get_snapshot(second.connection_id, decode_config=_decode).config == _Config(network="two")
        with pytest.raises(MultipleResultsFound):
            AdapterConfigRepository(env.get_session(), tenant.tenant_id).get_by_tenant()
        other = TenantFactory()
        with pytest.raises(NoResultFound):
            ConnectionRepository(env.get_session(), other.tenant_id).get_snapshot(
                first.connection_id, decode_config=_decode
            )


def test_placements_roundtrip_multiple_connections_and_do_not_read_legacy_json(integration_db):
    with BareIntegrationEnv() as env:
        tenant = TenantFactory()
        connection = AdapterConfigFactory(tenant=tenant)
        second = AdapterConfigFactory(tenant=tenant)
        buy = MediaBuyFactory(tenant=tenant)
        [purchase] = buy.packages
        package_id = purchase.package_id
        booked_version_id = purchase.booked_version_id
        assert booked_version_id > 0
        repo = PlacementRepository(env.get_session(), tenant.tenant_id)
        expected = Placement(
            connection_id=connection.connection_id,
            media_buy_id=buy.media_buy_id,
            advertiser_id="vendor-advertiser",
            order_id="vendor-order",
            line_items={package_id: ("line-one", "line-two")},
            line_item_creative_sizes={"line-one": (), "line-two": ()},
            product_configs={package_id: MockProductConfig()},
        )
        repo.save(expected)
        repo.save(
            Placement(
                connection_id=second.connection_id,
                media_buy_id=buy.media_buy_id,
                advertiser_id="other-advertiser",
                order_id="other-order",
                line_items={package_id: ("other-line",)},
                product_configs={package_id: MockProductConfig()},
            )
        )
        env.get_session().commit()
        env.get_session().expire_all()
        assert repo.get(buy.media_buy_id, connection.connection_id) == expected
        for retargeted in (
            expected.model_copy(update={"order_id": "different-order"}),
            expected.model_copy(update={"line_items": {package_id: ("different-line",)}}),
        ):
            with pytest.raises(ValueError, match="cannot be retargeted"):
                repo.save(retargeted)
            assert repo.get(buy.media_buy_id, connection.connection_id) == expected
        [other_placement] = [
            row for row in repo.list_for_buy(buy.media_buy_id) if row.connection_id == second.connection_id
        ]
        assert dict(other_placement.product_configs) == {package_id: MockProductConfig()}
        assert len(repo.list_for_buy(buy.media_buy_id)) == 2
        assert (purchase.booked_version_id, purchase.booked_version.product_id) == (
            booked_version_id,
            FIXTURE_PRODUCT_ID,
        )
        assert set(purchase.booked_version.terms.connections) == {connection.connection_id, second.connection_id}
        assert {
            key: (terms.adapter_key, terms.document["daily_impressions"])
            for key, terms in purchase.booked_version.terms.connections.items()
        } == {connection.connection_id: ("mock", 10000), second.connection_id: ("mock", 10000)}
        other = TenantFactory()
        foreign = PlacementRepository(env.get_session(), other.tenant_id)
        assert foreign.list_for_buy(buy.media_buy_id) == []
        with pytest.raises(NoResultFound):
            foreign.save(expected)
    assert expected.line_items[package_id] == ("line-one", "line-two")


def test_order_only_package_membership_survives_roundtrip(integration_db):
    with BareIntegrationEnv() as env:
        tenant = TenantFactory()
        connection = AdapterConfigFactory(tenant=tenant)
        buy = MediaBuyFactory(tenant=tenant)
        [purchase] = buy.packages
        booked_version_id = purchase.booked_version_id
        assert booked_version_id > 0
        expected = Placement(
            connection_id=connection.connection_id,
            media_buy_id=buy.media_buy_id,
            advertiser_id="a",
            order_id="mock-order",
            line_items={purchase.package_id: ()},
            product_configs={purchase.package_id: MockProductConfig()},
        )
        repo = PlacementRepository(env.get_session(), tenant.tenant_id)
        repo.save(expected)
        env.get_session().commit()
        env.get_session().expire_all()
        assert repo.get(buy.media_buy_id, connection.connection_id) == expected
        assert (purchase.booked_version_id, purchase.booked_version.product_id) == (
            booked_version_id,
            FIXTURE_PRODUCT_ID,
        )
        assert set(purchase.booked_version.terms.connections) == {connection.connection_id}
        terms = purchase.booked_version.terms.connections[connection.connection_id]
        assert (terms.adapter_key, terms.document["daily_impressions"]) == ("mock", 10000)


def test_a_second_network_cannot_inherit_the_original_networks_inventory(integration_db):
    from src.core.database.repositories.product import ProductRepository
    from tests.factories import GAMInventoryFactory, ProductFactory, ProductInventoryMappingFactory

    with BareIntegrationEnv() as env:
        tenant = TenantFactory()
        original = AdapterConfigFactory(tenant=tenant, connection_id=tenant.tenant_id, adapter_type="google_ad_manager")
        second = AdapterConfigFactory(tenant=tenant, adapter_type="google_ad_manager")
        slots = {"creative_placeholders": [{"width": 300, "height": 250}]}
        product = ProductFactory(tenant=tenant, implementation_config={**slots, "targeted_ad_unit_ids": ["explicit"]})
        GAMInventoryFactory(tenant=tenant, inventory_type="ad_unit", inventory_id="original-unit")
        ProductInventoryMappingFactory(product=product, inventory_type="ad_unit", inventory_id="original-unit")

        repo = ProductRepository(env.get_session(), tenant.tenant_id)
        repo.add_connection(product.product_id, original.connection_id)
        repo.set_connection_config(product, second.connection_id, {**slots, "targeted_ad_unit_ids": ["second-unit"]})
        documents = repo.connection_inputs([product.product_id])[product.product_id].documents

        assert documents[original.connection_id]["targeted_ad_unit_ids"] == ["original-unit"]
        assert documents[second.connection_id]["targeted_ad_unit_ids"] == ["second-unit"]
