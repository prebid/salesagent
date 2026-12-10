"""The shared adapter values retain executable content across approval hashing."""

from collections.abc import Mapping
from copy import deepcopy
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from src.core.adapter_types import AdServerConnection, ConnectionConfig, Placement, Plan, ProductConfig
from src.core.traffic_carrier import TrafficSize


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


def _placement(**facts: Any) -> Placement:
    return Placement(
        connection_id="connection-a",
        media_buy_id="seller-buy",
        advertiser_id="opaque-account",
        order_id="opaque-order",
        line_items={"package-a": ("opaque-line:7",), "package-b": ("external-X",)},
        **facts,
    )


def test_booked_configs_are_read_only_and_survive_simulation_rollback_copy() -> None:
    config = ProductConfig()
    source = {"package-a": config}
    placed = _placement(product_configs=source)
    source.clear()
    assert dict(deepcopy(placed).product_configs) == {"package-a": config}
    with pytest.raises(TypeError):
        placed.product_configs["package-b"] = config


def test_existing_id_only_placement_has_unknown_booked_sizes() -> None:
    assert _placement().line_item_creative_sizes is None


@pytest.mark.parametrize(
    "sizes",
    [
        None,
        {},
        {"opaque-line:7": ()},
        {"opaque-line:7": (TrafficSize(width=300, height=250),)},
        {
            "external-X": (TrafficSize(width=728, height=90),),
            "opaque-line:7": (TrafficSize(width=300, height=250),),
        },
    ],
)
def test_placement_retains_scoped_actual_sizes_and_unknown_or_empty_facts(
    sizes: Mapping[str, tuple[TrafficSize, ...]] | None,
) -> None:
    placed = _placement(line_item_creative_sizes=sizes)
    assert placed.line_item_creative_sizes == sizes
    if sizes is not None and "external-X" not in sizes:
        assert "external-X" not in placed.line_item_creative_sizes
    assert placed.line_items["package-a"] == ("opaque-line:7",)
    assert placed.line_items["package-b"] == ("external-X",)


def test_placement_rejects_booked_sizes_for_another_placement() -> None:
    with pytest.raises(ValidationError) as error:
        _placement(line_item_creative_sizes={"foreign-line": (TrafficSize(width=300, height=250),)})
    assert [(item["loc"], item["type"]) for item in error.value.errors()] == [((), "value_error")]


class _PlacedPlan(Plan):
    placement: Placement


def test_approval_hash_distinguishes_unknown_empty_and_actual_booked_sizes() -> None:
    plans = [
        _PlacedPlan(placement=_placement(line_item_creative_sizes=sizes))
        for sizes in (None, {"opaque-line:7": ()}, {"opaque-line:7": (TrafficSize(width=300, height=250),)})
    ]
    assert len({plan.content_hash for plan in plans}) == 3
