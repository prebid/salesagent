"""Factories for the seller's cached GAM reporting rows."""

from datetime import UTC, datetime

from factory import LazyFunction, Sequence

from src.core.database.models import GAMLineItem
from tests.factories.core import ParentRow, ParentRowsFactory, TenantFactory


class GAMLineItemFactory(ParentRowsFactory):
    class Meta:
        model = GAMLineItem
        sqlalchemy_session = None
        sqlalchemy_session_persistence = "commit"

    tenant = ParentRow(("tenant_id",), TenantFactory)
    line_item_id = Sequence(lambda n: f"{6000000 + n}")
    order_id = "5000001"
    name = "Cached line item"
    status = "DELIVERING"
    line_item_type = "STANDARD"
    cost_type = "CPM"
    cost_per_unit = 5.0
    stats_impressions = 2500
    stats_clicks = 10
    last_synced = LazyFunction(lambda: datetime.now(UTC))
