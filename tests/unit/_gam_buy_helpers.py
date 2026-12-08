"""Shared GAM buy fixtures for native-plan and legacy-payload unit checks."""

import copy
import json
from pathlib import Path
from typing import Any

from adcp.types.domains.core.package_format_snapshot import PackageFormatSnapshot

from src.adapters.gam.managers.orders import GAMOrdersManager
from src.adapters.gam_implementation_config_schema import GAMProductConfig
from src.core.adapter_types import BuyToPlace
from src.core.format_resolver import package_format_snapshot
from src.core.schemas import MediaPackage
from tests.factories import PrincipalFactory

_VECTORS = json.loads((Path(__file__).parents[1] / "fixtures" / "gam_buy_plan_vectors.json").read_text())["vectors"]


def _buy(document: dict) -> BuyToPlace[GAMProductConfig]:
    value = copy.deepcopy(document)
    for package in value["packages"]:
        package["formats_to_provide"] = tuple(
            package_format_snapshot(declaration, product_id=package["product_id"])
            for declaration in package["formats_to_provide"]
        )
    return BuyToPlace[GAMProductConfig].model_validate(value)


def _adapter(connection: dict):
    from src.adapters.gam.connection_config import GAMConnectionConfig
    from src.adapters.google_ad_manager import GoogleAdManager

    identity = PrincipalFactory.make_identity(platform_mappings={"google_ad_manager": {"advertiser_id": "999"}})
    return GoogleAdManager.from_connection_config(GAMConnectionConfig(**connection), identity=identity)


class _RecordingLineItemService:
    """The GAM ``LineItemService``, recording what it was asked to create."""

    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []

    def createLineItems(self, line_items: list[dict[str, Any]]) -> list[dict[str, Any]]:  # noqa: N802
        self.created.extend(line_items)
        return [{"id": 11111111 + index} for index, _ in enumerate(line_items)]


class _StubClientManager:
    """A GAM client that serves only the one service this path calls."""

    def __init__(self, line_item_service: _RecordingLineItemService) -> None:
        self._line_item_service = line_item_service

    def get_service(self, name: str):
        assert name == "LineItemService", f"unexpected GAM service requested: {name}"
        return self._line_item_service


def _placed_line_item(package: MediaPackage, impl_config: dict[str, Any] | None = None) -> dict[str, Any]:
    """The single line item GAM was asked to create for *package*.

    ``targeted_ad_unit_ids`` and ``package_pricing_info`` are present because
    ``create_line_items`` refuses a product with no inventory targeting and a package with no
    pricing before it reaches any format work. Both are fixture plumbing and nothing here
    asserts on either.
    """
    from datetime import UTC, datetime

    service = _RecordingLineItemService()
    manager = GAMOrdersManager(_StubClientManager(service), advertiser_id="adv_1", trafficker_id="traf_1")

    config: dict[str, Any] = {"targeted_ad_unit_ids": ["23312403859"]}
    config.update(impl_config or {})

    manager.create_line_items(
        order_id="99887766",
        packages=[package],
        start_time=datetime(2026, 1, 1, tzinfo=UTC),
        end_time=datetime(2026, 1, 31, tzinfo=UTC),
        network_time_zone="America/New_York",
        products_map={package.package_id: {"implementation_config": config}},
        package_pricing_info={
            package.package_id: {
                "pricing_model": "cpm",
                "rate": 5.0,
                "currency": "USD",
                "is_fixed": True,
            }
        },
    )

    assert len(service.created) == 1, f"expected one line item, got {len(service.created)}"
    return service.created[0]


def _canonical_only_package(*snapshots: PackageFormatSnapshot) -> MediaPackage:
    """A package whose contract is canonical ONLY -- no deprecated references at all.

    ``format_ids=[]`` is the shape that made this change necessary rather than tidy: a
    declaration asserting no ``v1_format_ref`` has no legal name in that array
    (``registries/v1-canonical-mapping.json`` forbids synthesizing one), so this is what
    reached the adapter and fell through to the product's seeded config.
    """
    return MediaPackage(
        package_id="pkg_1",
        name="Canonical package",
        delivery_type="non_guaranteed",
        cpm=5.0,
        impressions=1000,
        format_ids=[],
        formats_to_provide=list(snapshots),
        product_id="prod_1",
    )
