"""The configured GAM network's creative templates, as the e2e harness names them for a scenario.

Pure logic over a stand-in for Google's SOAP client, the one system here a test cannot
call: which template ``ConfiguredGamNetwork.hold_template`` picks for a scenario's template
id, and how a read-back reports it. No test here reaches a network. The live realization
runs only where the environment configures one (``ToolingSettings.gam_suite_network``).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from src.core.config import GamSuiteNetwork
from tests.harness.gam_network import ConfiguredGamNetwork, scenario_named


class _Zeep:
    """A GAM answer as ``scenario_named`` reads one: its set fields, and the name of its type."""

    def __init__(self, type_name: str, **values: Any) -> None:
        self.__values__ = values
        self._xsd_type = SimpleNamespace(name=type_name)


class _TemplateService:
    """GAM's ``CreativeTemplateService`` holding *templates*, recording each query it answers."""

    def __init__(self, templates: list[dict[str, Any]]) -> None:
        self._templates = templates
        self.queries: list[str] = []

    def getCreativeTemplatesByStatement(self, statement: dict[str, Any]) -> dict[str, Any]:  # noqa: N802 - GAM's SOAP operation name
        self.queries.append(statement["query"])
        return {"results": self._templates}


def _network_holding(
    templates: list[dict[str, Any]], **extra_services: Any
) -> tuple[ConfiguredGamNetwork, _TemplateService]:
    """A configured network whose client manager is a stand-in that answers with *templates*."""
    service = _TemplateService(templates)
    services = {
        "CreativeTemplateService": service,
        "UserService": SimpleNamespace(getCurrentUser=lambda: {"id": 2000001}),
        "NetworkService": SimpleNamespace(
            getCurrentNetwork=lambda: {"timeZone": "America/New_York", "currencyCode": "USD"}
        ),
        **extra_services,
    }
    network = ConfiguredGamNetwork(
        GamSuiteNetwork(service_account_json="{}", network_code="123456", advertiser_id="3000001", ad_unit_ids=()),
        manager=SimpleNamespace(get_service=services.__getitem__),
    )
    return network, service


_HELD = [
    {"id": 10001, "isNativeEligible": False},
    {"id": 10004400, "isNativeEligible": True},
    {"id": 10004520, "isNativeEligible": True},
]


def test_a_scenarios_template_is_the_first_active_native_eligible_one_the_network_holds():
    network, service = _network_holding(_HELD)

    assert network.hold_template(template_id="987654") == "10004400"
    assert "status = 'ACTIVE'" in service.queries[0]


def test_each_template_id_of_a_scenario_names_its_own_template_once():
    network, service = _network_holding(_HELD)

    held = [network.hold_template(template_id=template_id) for template_id in ("987654", "12345678", "987654")]

    assert held == ["10004400", "10004520", "10004400"]
    assert len(service.queries) == 2


def test_a_network_with_no_native_template_left_fails_the_scenario_by_name():
    network, _ = _network_holding(_HELD[:2])
    network.hold_template(template_id="987654")

    with pytest.raises(AssertionError, match="native-eligible creative template to name '12345678'"):
        network.hold_template(template_id="12345678")


def test_a_held_template_is_read_back_under_the_scenarios_id_as_an_integer():
    network, _ = _network_holding(_HELD)
    network.hold_template(template_id="987654")
    line_item = _Zeep(
        "LineItem",
        creativePlaceholders=[
            _Zeep(
                "CreativePlaceholder",
                size=_Zeep("Size", width=1, height=1, isAspectRatio=False),
                creativeSizeType="NATIVE",
                creativeTemplateId=10004400,
            )
        ],
    )

    (read_back,) = scenario_named([line_item], network._scenario_ids)

    (placeholder,) = read_back["creativePlaceholders"]
    assert placeholder == {
        "size": {"width": 1, "height": 1},
        "creativeSizeType": "NATIVE",
        "creativeTemplateId": 987654,
    }
    assert type(placeholder["creativeTemplateId"]) is int


def test_creative_readback_queries_only_the_named_creatives():
    queries = []

    def orders(statement):
        queries.append(("orders", statement["query"]))
        return {"results": []}

    def creatives(statement):
        queries.append(("creatives", statement["query"]))
        return {"results": [_Zeep("ImageRedirectCreative", id=99)]}

    network, _ = _network_holding(
        [],
        OrderService=SimpleNamespace(getOrdersByStatement=orders),
        CreativeService=SimpleNamespace(getCreativesByStatement=creatives),
    )

    assert network.created("CreativeService", "createCreatives", recorded_creative_ids=lambda: ["99"]) == [
        {"id": 99, "xsi_type": "ImageRedirectCreative"}
    ]
    assert [service for service, _ in queries] == ["creatives"], queries
