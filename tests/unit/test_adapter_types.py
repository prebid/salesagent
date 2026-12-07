"""The shared adapter values retain executable content across approval hashing."""

from decimal import Decimal
from typing import Any

import pytest

from src.core.adapter_types import AdServerConnection, ConnectionConfig, Plan


class _NetworkConfig(ConnectionConfig):
    network_code: str


class _BookingPlan(Plan):
    connection: AdServerConnection
    package_ids: tuple[str, ...]
    payload: dict[str, Any]


def _booking_plan(*, network: str = "network-a", packages: tuple[str, ...] = ("pkg-a", "pkg-b")) -> _BookingPlan:
    return _BookingPlan(
        connection=AdServerConnection(
            connection_id="conn-a",
            tenant_id="tenant-a",
            adapter_key="gam",
            config=_NetworkConfig(network_code=network),
        ),
        package_ids=packages,
        payload={"budget": Decimal("123.45"), "context": {"placement": "slot-a"}},
    )


def test_approval_hash_includes_registered_config_subclass_fields() -> None:
    assert _booking_plan(network="network-a").content_hash != _booking_plan(network="network-b").content_hash


def test_approval_hash_preserves_package_order() -> None:
    assert _booking_plan().content_hash != _booking_plan(packages=("pkg-b", "pkg-a")).content_hash


def test_approval_hash_is_independent_of_mapping_insertion_order() -> None:
    first = _booking_plan()
    second = first.model_copy(update={"payload": {"context": {"placement": "slot-a"}, "budget": Decimal("123.45")}})
    assert first.content_hash == second.content_hash


class _ExclusionNamedPlan(Plan):
    context: dict[str, str] | None = None
    idempotency_key: str | None = None
    governance_context: dict[str, str] | None = None
    push_notification_config: dict[str, Any] | None = None


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ({"context": {"placement": "slot-a"}}, {"context": {"placement": "slot-b"}}),
        ({"idempotency_key": "operation-a"}, {"idempotency_key": "operation-b"}),
        ({"governance_context": {"constraint": "a"}}, {"governance_context": {"constraint": "b"}}),
        (
            {"push_notification_config": {"authentication": {"credentials": "vendor-input-a"}}},
            {"push_notification_config": {"authentication": {"credentials": "vendor-input-b"}}},
        ),
    ],
)
def test_request_hash_exclusions_do_not_remove_executable_plan_content(
    before: dict[str, Any], after: dict[str, Any]
) -> None:
    first = _ExclusionNamedPlan.model_validate(before)
    second = _ExclusionNamedPlan.model_validate(after)
    assert first.content_hash != second.content_hash


def test_approval_hash_tracks_mutated_nested_payload_instead_of_stale_cached_hash() -> None:
    plan = _booking_plan()
    approved = plan.content_hash
    plan.payload["context"]["placement"] = "slot-b"
    assert plan.content_hash != approved
