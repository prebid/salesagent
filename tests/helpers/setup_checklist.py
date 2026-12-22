"""Read the setup checklist the two ways production builds it, and hold them to one answer.

``SetupChecklistService`` answers on two paths: ``get_setup_status()`` for one tenant and
``get_bulk_setup_status()`` for the dashboard. Both build through one function from grouped
counts, and the bulk path caches, so "the bulk path grades a task the way the per-tenant path
does" is still an answer a test can check.

This module is the one place that check lives. The bulk path caches what it builds for five
minutes, so a check that skips ``clear_cache()`` can read a stale bulk status and pass
without comparing anything; one copy of the sequence means one place to get that right.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock, patch

from src.core.adapter_factory import seller_ad_server
from src.core.database.repositories.publisher import NO_PUBLISHERS, AuthorizedCounts
from src.services.setup_checklist_service import SetupChecklistService

_SERVICE = "src.services.setup_checklist_service"


@contextmanager
def checklist_counts(
    tenant_id: str,
    *,
    currencies: int = 0,
    budget_limits: int = 0,
    inventory: int = 0,
    products: int = 0,
    principals: int = 0,
    authorized: AuthorizedCounts = NO_PUBLISHERS,
) -> Iterator[None]:
    """The grouped counts the checklist reads for *tenant_id*, for a unit test whose session is mocked.

    The checklist counts per tenant through ``count_by_tenant`` (currency limits, those with a
    daily budget, GAM inventory, products), ``count_principals_by_tenant`` and
    ``count_authorized_by_tenant``; each answers here with the number given.
    """

    def by_model(_session: object, column: Any, _tenant_ids: object, *conditions: object) -> dict[str, int]:
        counts = {"CurrencyLimit": budget_limits if conditions else currencies, "GAMInventory": inventory}
        return {tenant_id: counts.get(column.class_.__name__, products)}

    with (
        patch(f"{_SERVICE}.count_by_tenant", side_effect=by_model),
        patch(f"{_SERVICE}.count_principals_by_tenant", return_value={tenant_id: principals}),
        patch(f"{_SERVICE}.count_authorized_by_tenant", return_value={tenant_id: authorized}),
    ):
        yield


@contextmanager
def checklist_session() -> Iterator[MagicMock]:
    """One mocked session for both of the checklist's reads, for a unit test: its own, and the
    factory's read of the tenant's ad-server record and settings (``seller_ad_server``),
    so the two agree on the record."""
    with (
        patch("src.services.setup_checklist_service.get_db_session") as mock_db,
        patch("src.core.database.database_session.get_db_session", mock_db),
    ):
        yield mock_db


def checklist_on_both_paths(tenant_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """The tenant's setup status from the per-tenant path and from the bulk path, uncached.

    Returns ``(single, bulk)`` for a caller that compares more than one task.
    """
    SetupChecklistService.clear_cache()
    single = SetupChecklistService(tenant_id).get_setup_status()
    configured = seller_ad_server(tenant_id).settings.is_configured()
    bulk = SetupChecklistService.get_bulk_setup_status({tenant_id: configured})[tenant_id]
    return single, bulk


def _task(status: dict[str, Any], section: str, key: str, path: str) -> dict[str, Any]:
    tasks = {task["key"]: task for task in status[section]}
    assert key in tasks, f"the {path} path has no {section!r} task {key!r}; it has {sorted(tasks)}"
    return tasks[key]


def checklist_task_on_both_paths(tenant_id: str, section: str, key: str) -> dict[str, Any]:
    """One checklist task, read from both paths; fails unless the two are equal.

    *section* is ``"critical"``, ``"recommended"`` or ``"optional"``. Returns the task as the
    per-tenant path reports it.
    """
    single, bulk = checklist_on_both_paths(tenant_id)
    single_task = _task(single, section, key, "per-tenant")
    bulk_task = _task(bulk, section, key, "bulk")
    assert bulk_task == single_task, f"the dashboard's bulk path grades the {section} task {key!r} differently"
    return single_task
