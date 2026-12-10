"""Native GAM planning is graded at its complete public value interface (RFC #2529)."""

import copy
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from src.core.adapter_types import PlanRefusal
from src.core.errors.details import ErrorProblem
from tests.unit._gam_buy_helpers import _VECTORS, _adapter, _buy


@pytest.mark.parametrize("vector", _VECTORS, ids=lambda vector: vector["id"])
def test_native_buy_plan_vectors(vector: dict) -> None:
    from src.adapters.gam.buy_plan import GAMBuyPlan

    result = _adapter(vector["connection"]).plan(_buy(vector["buy"]))

    if "problems" in vector["expected"]:
        assert isinstance(result, PlanRefusal)
        facts = [
            problem.model_dump(mode="json", exclude_none=True) | {"package_id": problem.package_id}
            for problem in result.problems
        ]
        assert facts == vector["expected"]["problems"]
    else:
        assert isinstance(result, GAMBuyPlan)
        assert result.model_dump(mode="json") == vector["expected"]["plan"]


def test_native_media_refusal_preserves_authored_field_and_shared_facts() -> None:
    vector = copy.deepcopy(_VECTORS[0])
    package = vector["buy"]["packages"][0]
    package["targeting_overlay"] = {"media_type_any_of": ["audio"]}

    result = _adapter(vector["connection"]).plan(_buy(vector["buy"]))

    assert isinstance(result, PlanRefusal)
    assert result.problems == (
        ErrorProblem(
            code="UNSUPPORTED_FEATURE",
            subject_type="package",
            subject_id=package["package_id"],
            field="media_type_any_of",
            package_id=package["package_id"],
            rejected_value="audio",
            accepted_values=["display", "native", "video"],
        ),
    )


def test_execution_materialization_cannot_mutate_the_approved_plan() -> None:
    from src.adapters.gam.buy_plan import GAMBuyPlan, materialize_line_item

    vector = _VECTORS[0]
    result = _adapter(vector["connection"]).plan(_buy(vector["buy"]))
    assert isinstance(result, GAMBuyPlan)
    before = result.model_dump(mode="json")
    approved = result.content_hash

    first = materialize_line_item(result.line_items[0], order_id="111", now=datetime(2030, 1, 2, 10, tzinfo=UTC))
    second = materialize_line_item(result.line_items[0], order_id="222", now=datetime(2030, 1, 3, 10, tzinfo=UTC))

    assert first["orderId"] == 111
    assert second["orderId"] == 222
    assert first["primaryGoal"] == {"goalType": "LIFETIME", "unitType": "IMPRESSIONS", "units": 32123}
    assert first["costPerUnit"] == {"currencyCode": "USD", "microAmount": 5000000}
    first["targeting"]["inventoryTargeting"]["targetedAdUnits"][0]["adUnitId"] = 99999
    assert result.model_dump(mode="json") == before
    assert result.content_hash == approved


def test_native_plan_reads_only_normally_initialized_values() -> None:
    from src.adapters.gam.buy_plan import GAMBuyPlan

    vector = next(vector for vector in _VECTORS if vector["id"] == "geo-country-include-exclude")
    buy = _buy(vector["buy"])
    with (
        patch("src.core.database.database_session.get_db_session", side_effect=AssertionError("planner DB access")),
        patch("src.core.security.outbound_http.send", side_effect=AssertionError("planner HTTP access")),
        patch("src.core.security.outbound_http.asend", side_effect=AssertionError("planner HTTP access")),
        patch("src.adapters.google_ad_manager.GAMClientManager", side_effect=AssertionError("planner client access")),
        patch(
            "src.adapters.gam.connection_config.GAMConnectionConfig.execution_credential",
            side_effect=AssertionError("planner auth access"),
        ),
        patch("src.adapters.gam.buy_plan.datetime", wraps=datetime) as planner_clock,
        patch("src.adapters.gam.managers.orders.datetime", wraps=datetime) as legacy_clock,
    ):
        planner_clock.now.side_effect = AssertionError("planner clock access")
        planner_clock.utcnow.side_effect = AssertionError("planner clock access")
        legacy_clock.now.side_effect = AssertionError("planner clock access")
        adapter = _adapter(vector["connection"])
        with (
            patch("builtins.open", side_effect=AssertionError("planner filesystem access")),
            patch("pathlib.Path.open", side_effect=AssertionError("planner filesystem access")),
        ):
            result = adapter.plan(buy)

    assert isinstance(result, GAMBuyPlan)
    assert (
        result.line_items[0].line_item["targeting"]["geoTargeting"]
        == vector["expected"]["plan"]["line_items"][0]["line_item"]["targeting"]["geoTargeting"]
    )


def test_semantically_equal_flights_and_money_have_one_approval_hash() -> None:
    from src.adapters.gam.buy_plan import GAMBuyPlan

    vector = _VECTORS[0]
    first_buy = copy.deepcopy(vector["buy"])
    first_buy["packages"][0]["targeting_overlay"] = {
        "custom": {"gam": {"key_values": {"91": "news", "89": "sports'news"}}}
    }
    second_buy = copy.deepcopy(first_buy)
    second_buy["packages"][0]["targeting_overlay"]["custom"]["gam"]["key_values"] = {"89": "sports'news", "91": "news"}
    first_buy["start_time"] = "2030-01-01T01:00:00Z"
    second_buy["start_time"] = "2029-12-31T20:00:00-05:00"
    second_buy["end_time"] = "2030-01-11T05:00:00-05:00"
    second_buy["packages"][0]["unit_cost"] = "5.0000"
    second_buy["packages"][0]["budget"] = "123.4500"
    second_buy["total_budget"] = "123.4500"
    connection = dict(
        vector["connection"],
        order_name_template="{start_date}-{date_range}-{month_year}",
        custom_targeting_value_ids={"89": {"sports'news": "90"}, "91": {"news": "92"}},
    )
    adapter = _adapter(connection)

    first = adapter.plan(_buy(first_buy))
    second = adapter.plan(_buy(second_buy))

    assert isinstance(first, GAMBuyPlan)
    assert isinstance(second, GAMBuyPlan)
    assert first.content_hash == second.content_hash
    assert first.model_dump(mode="json") == second.model_dump(mode="json")


def test_exact_money_does_not_depend_on_ambient_decimal_precision() -> None:
    from decimal import localcontext

    from src.adapters.gam.buy_plan import GAMBuyPlan

    vector = _VECTORS[0]
    document = copy.deepcopy(vector["buy"])
    exact = "123456789012345678901234567890.123456789"
    document["packages"][0]["budget"] = exact
    document["total_budget"] = exact
    buy = _buy(document)
    adapter = _adapter(vector["connection"])

    with localcontext() as context:
        context.prec = 2
        result = adapter.plan(buy)

    assert isinstance(result, GAMBuyPlan)
    assert str(result.line_items[0].price_goal.budget) == exact


def test_placement_inventory_conforms_to_captured_google_wsdl() -> None:
    from lxml import etree

    from src.adapters.gam.buy_plan import GAMBuyPlan

    vector = next(vector for vector in _VECTORS if vector["id"] == "placement-inventory-wsdl-shape")
    result = _adapter(vector["connection"]).plan(_buy(vector["buy"]))
    assert isinstance(result, GAMBuyPlan)
    document = etree.parse(str(Path(__file__).parents[1] / "fixtures" / "gam_inventory_targeting.xsd"))
    namespace = document.getroot().get("targetNamespace")
    root = etree.Element(etree.QName(namespace, "InventoryTargeting"))
    for field, values in result.line_items[0].line_item["targeting"]["inventoryTargeting"].items():
        for value in values:
            node = etree.SubElement(root, etree.QName(namespace, field))
            node.text = str(value)
    etree.XMLSchema(document).assertValid(root)


def test_flat_rate_materializes_exact_cpd_from_approved_remaining_flight_rule() -> None:
    from src.adapters.gam.buy_plan import GAMBuyPlan, materialize_line_item

    vector = next(vector for vector in _VECTORS if vector["id"] == "pricing-flat_rate")
    result = _adapter(vector["connection"]).plan(_buy(vector["buy"]))
    assert isinstance(result, GAMBuyPlan)
    payload = materialize_line_item(result.line_items[0], order_id="111", now=datetime(2030, 1, 3, 10, tzinfo=UTC))
    assert payload["costPerUnit"] == {"currencyCode": "USD", "microAmount": 625000}
    assert payload["primaryGoal"] == {"goalType": "DAILY", "unitType": "IMPRESSIONS", "units": 100}
