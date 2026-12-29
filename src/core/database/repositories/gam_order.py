"""Tenant-scoped access to the GAM orders and line items an orders sync stores (``gam_orders``, ``gam_line_items``)."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime
from functools import partial

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from src.core.database.integrity import resolve_or_write
from src.core.database.models import GAMLineItem, GAMOrder
from src.core.database.repositories.base import Repository
from src.core.operator_errors import LineItemNotFound, OrderNotFound


def _store[R: (GAMOrder, GAMLineItem)](
    session: Session, row: R, stored: Callable[[], R | None], constraint: str
) -> None:
    """Write the synced *row*, or, when *stored* finds the row already there, the values *row* carries onto it.

    *row* carries only the columns the sync read, so a column it did not read keeps its stored
    value. A sync that loses the insert race to a concurrent one updates the winner's row the same
    way (:func:`resolve_or_write`).
    """
    existing = resolve_or_write(session, conflict=stored, write=partial(session.add, row), constraint=constraint)
    if existing is not None:
        state = inspect(row)
        for column in state.dict.keys() & state.mapper.column_attrs.keys():
            setattr(existing, column, state.dict[column])


class GAMOrderRepository(Repository):
    """Tenant-scoped access to the stored GAM orders.

    Args:
        session: SQLAlchemy session (caller manages lifecycle).
        tenant_id: Tenant scope for all queries.
    """

    NOT_FOUND = OrderNotFound

    def __init__(self, session: Session, tenant_id: str) -> None:
        self._session = session
        self._tenant_id = tenant_id

    def get(self, order_id: str) -> GAMOrder | None:
        """The stored order *order_id* of this tenant, or ``None``."""
        return self._session.scalars(select(GAMOrder).filter_by(tenant_id=self._tenant_id, order_id=order_id)).first()

    def save_synced(self, orders: Iterable[GAMOrder], synced_at: datetime) -> None:
        """Store *orders*, as an orders sync read them at *synced_at*, as this tenant's: new, or over the stored order."""
        for order in orders:
            order.tenant_id, order.last_synced = self._tenant_id, synced_at
            _store(self._session, order, partial(self.get, order.order_id), "uq_gam_orders")


class GAMLineItemRepository(Repository):
    """Tenant-scoped access to the stored GAM line items.

    Args:
        session: SQLAlchemy session (caller manages lifecycle).
        tenant_id: Tenant scope for all queries.
    """

    NOT_FOUND = LineItemNotFound

    def __init__(self, session: Session, tenant_id: str) -> None:
        self._session = session
        self._tenant_id = tenant_id

    def get(self, line_item_id: str) -> GAMLineItem | None:
        """The stored line item *line_item_id* of this tenant, or ``None``."""
        return self._session.scalars(
            select(GAMLineItem).filter_by(tenant_id=self._tenant_id, line_item_id=line_item_id)
        ).first()

    def save_synced(self, line_items: Iterable[GAMLineItem], synced_at: datetime) -> None:
        """Store *line_items*, as an orders sync read them at *synced_at*, as this tenant's: new, or over the stored one."""
        for line_item in line_items:
            line_item.tenant_id, line_item.last_synced = self._tenant_id, synced_at
            _store(self._session, line_item, partial(self.get, line_item.line_item_id), "uq_gam_line_items")
