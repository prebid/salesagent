"""The asset dict production builds is the asset dict an adapter reads.

WHY THIS EXISTS. ``AdServerAdapter.add_creative_assets`` declared
``assets: list[dict[str, Any]]`` (``src/adapters/base.py``), so the producer of that dict
and its consumers could not disagree at the type level — and they disagreed for a year. The
one producer, ``_build_adapter_asset_from_creative``, writes ``creative_id``; GAM's
creatives manager reads ``creative_id``; the mock ad server read ``id``, a key no producer
writes. Every create_media_buy that uploaded a creative through the real mock adapter
raised ``KeyError: 'id'``, which the create path's catch-all turned into SERVICE_UNAVAILABLE
with no field and no details — a transient-recovery answer to a request that could never
succeed (salesagent-jzzaz; the masking is salesagent-q28ss).

No in-process BDD transport could see it: the harness replaces ``get_adapter`` with a
MagicMock, so ``add_creative_assets`` was a mock call that returned a truthy mock. It showed
only on ``e2e_rest``, where the live server patches nothing and the real adapter runs.

WHAT THIS GRADES, and why it is not a key literal. The asset comes from production's own
builder and reaches the adapter unmodified, and the assertion reads back the creative the
adapter NAMES. So it fails for any future drift on either side of the dict, in either
direction, without naming the key it is defending.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from src.adapters import mock
from src.core.database.repositories.product import ProductRepository
from src.core.tools._creative_trafficking import _read_for_push
from src.core.tools.media_buy_create import _build_adapter_asset_from_creative
from tests.helpers.media_buy_approval import uploadable_creative
from tests.helpers.mock_adapter import create_mock_media_buy

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

#: The package the asset is assigned to. One name, used by the buy and by the assignment,
#: because an adapter that cannot find the package drops the asset for that reason instead.
PACKAGE_ID = "pkg_asset_contract"


def test_the_adapter_names_the_creative_the_builder_named(bound_factory_session):
    """An asset built by production and uploaded to the real mock adapter comes back named."""
    from tests.factories import CreativeFactory, PrincipalFactory, TenantFactory

    tenant = TenantFactory()
    principal_row = PrincipalFactory(tenant=tenant)
    creative = uploadable_creative(CreativeFactory, tenant=tenant, principal=principal_row, approved=True)
    bound_factory_session.commit()

    # Read as the retroactive push reads it, off the buy's package row and the creative's
    # assignment to it. A legacy creative on a package booked on a product that names its
    # format: the format spec states its size.
    from tests.factories import CreativeAssignmentFactory, ProductFactory
    from tests.factories.creative import DEFAULT_CREATIVE_AGENT_URL
    from tests.factories.creative_asset import LIBRARY_IMAGE_FORMAT
    from tests.factories.media_buy import bare_package_row, booked_on

    product = ProductFactory(
        tenant=tenant, format_ids=[{"agent_url": DEFAULT_CREATIVE_AGENT_URL, "id": LIBRARY_IMAGE_FORMAT}]
    )
    bound_factory_session.commit()
    package = bare_package_row("mb_asset_contract", PACKAGE_ID, product.product_id)
    package.package_config = booked_on(package.package_config, product)
    assignment = CreativeAssignmentFactory.build(
        creative=creative, media_buy_id="mb_asset_contract", package_id=PACKAGE_ID
    )
    carriers = _read_for_push(
        ProductRepository(bound_factory_session, tenant.tenant_id), creative, [package], [assignment]
    )
    asset = _build_adapter_asset_from_creative(
        creative,
        [
            {
                "package_id": PACKAGE_ID,
                "weight": 100,
                "platform_line_item_id": None,
                "creative": carriers[(PACKAGE_ID, creative.creative_id)],
            }
        ],
    )

    adapter = mock.Adapter(
        mock.Settings(),
        PrincipalFactory.make_identity(
            principal_id=principal_row.principal_id,
            tenant_id=tenant.tenant_id,
            platform_mappings={"mock": {"account_id": "acct_asset_contract"}},
        ),
    )

    statuses = adapter.add_creative_assets(
        create_mock_media_buy(adapter, package_id=PACKAGE_ID), [asset], datetime.now(UTC)
    )

    assert [status.creative_id for status in statuses] == [creative.creative_id]
