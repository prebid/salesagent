"""The external-client stand-in must preserve SOAP value and fault boundaries."""

import json
from copy import deepcopy
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from googleads.errors import GoogleAdsServerFault

from tests.helpers.gam_client import gam_fault, stub_gam_client


@pytest.mark.parametrize("reason", ["UnknownError.BOGUS", "QuotaError.NOT_FOUND", "QuotaError.EXCEEDED_QUOTA.extra"])
def test_injected_fault_rejects_non_vendor_reason_at_setup(reason: str) -> None:
    with pytest.raises(ValueError, match="selected version"):
        gam_fault(reason)


def test_injected_fault_has_generated_sdk_errors() -> None:
    fault = gam_fault("QuotaError.EXCEEDED_QUOTA")
    assert isinstance(fault, GoogleAdsServerFault)
    assert len(fault.errors) == 1
    error = fault.errors[0]
    assert error._xsd_type.name == "QuotaError"
    assert error["reason"] == "EXCEEDED_QUOTA"


def test_creative_request_and_reply_cannot_mutate_held_state() -> None:
    client = stub_gam_client()
    supplied = [
        {
            "xsi_type": "ThirdPartyCreative",
            "name": "held",
            "size": {"width": 300, "height": 250, "isAspectRatio": False},
            "snippet": "<b>held</b>",
        }
    ]
    before = deepcopy(supplied)
    answer = client.GetService("CreativeService").createCreatives(supplied)
    supplied[0]["size"]["width"] = 999
    answer[0]["size"]["height"] = 999
    held = client.created_objects[("CreativeService", "createCreatives")][0]
    assert held["size"] == before[0]["size"]


def test_schema_supported_operation_without_a_rule_is_refused() -> None:
    report = stub_gam_client().GetService("ReportService")
    with pytest.raises(NotImplementedError, match="no configured stand-in answer"):
        report.runReportJob(
            {
                "reportQuery": {
                    "dimensions": ["ORDER_ID"],
                    "columns": ["AD_SERVER_IMPRESSIONS"],
                    "dateRangeType": "YESTERDAY",
                }
            }
        )


@pytest.mark.parametrize("setting", ["network_fault", "current_user_fault"])
def test_invalid_factory_fault_is_rejected_before_use(setting: str) -> None:
    with pytest.raises(ValueError, match="selected version"):
        stub_gam_client(**{setting: "QuotaError.NOT_FOUND"})


def test_seeded_order_is_an_existing_network_object_for_actions() -> None:
    from googleads import ad_manager

    from tests.helpers.gam_client import SoapObject

    client = stub_gam_client()
    client.orders = [SoapObject(id=501, name="booked", status="DRAFT")]
    statement = ad_manager.StatementBuilder().Where("id = :orderId").WithBindVariable("orderId", 501).ToStatement()
    changed = client.GetService("OrderService").performOrderAction({"xsi_type": "ApproveAndOverbookOrders"}, statement)
    assert changed["numChanges"] == 1
    assert client.orders[0]["status"] == "APPROVED"


@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_owned_cleanup_runs_when_a_case_is_interrupted(tmp_path: Path, cleanup_fails: bool) -> None:
    from tests.helpers.gam_contract import ContractCase, GamContract, execute_case

    class CaseInterrupted(BaseException):
        pass

    cleaned: list[str] = []
    primary = CaseInterrupted()
    cleanup_error = RuntimeError("owned cleanup probe")

    def cleanup() -> None:
        cleaned.append("owned resource")
        if cleanup_fails:
            raise cleanup_error

    def interrupted(network: GamContract) -> None:
        network._cleanup.append(cleanup)
        raise primary

    expected = BaseExceptionGroup if cleanup_fails else CaseInterrupted
    with pytest.raises(expected) as caught:
        execute_case(ContractCase("interrupted", ("H03",), interrupted), live=False, destination=tmp_path / "case.json")
    assert cleaned == ["owned resource"]
    if cleanup_fails:
        assert isinstance(caught.value, BaseExceptionGroup)
        assert caught.value.exceptions[0] is primary
        cleanup_group = caught.value.exceptions[1]
        assert isinstance(cleanup_group, BaseExceptionGroup)
        assert cleanup_group.exceptions[0] is cleanup_error


def test_typed_archive_refusal_preserves_primary_cause_and_owned_identity(tmp_path: Path) -> None:
    from tests.helpers.gam_contract import ContractCase, GamContract, execute_case, fault_errors

    primary = RuntimeError("explicit case-failure control")
    refusal = gam_fault("PermissionError.PERMISSION_DENIED", service="OrderService")
    owned: list[str] = []
    retained: list[GamContract] = []

    def failing_case(network: GamContract) -> None:
        retained.append(network)
        order = network.order("failed-compensation")
        owned.append(str(order["id"]))
        network._cleanup.append(
            lambda: network.action("OrderService", "performOrderAction", "ArchiveOrders", f"id = {order['id']}")
        )
        service = network.service("OrderService")
        assert isinstance(service, MagicMock)
        original = service.performOrderAction.side_effect
        network._restore.append(lambda: setattr(service.performOrderAction, "side_effect", original))
        service.performOrderAction.side_effect = refusal
        network.events.append({"phase": "injected-fault", "operation": "performOrderAction"})
        raise primary

    destination = tmp_path / "failed-compensation.json"
    with pytest.raises(ExceptionGroup) as caught:
        execute_case(
            ContractCase("failed-compensation", ("H04", "G05"), failing_case), live=False, destination=destination
        )
    assert caught.value.exceptions[0] is primary
    cleanup = caught.value.exceptions[1]
    assert isinstance(cleanup, ExceptionGroup) and cleanup.exceptions[0] is refusal
    assert [(error["type"], error["reason"]) for error in fault_errors(refusal)] == [
        ("PermissionError", "PERMISSION_DENIED")
    ]
    artifact = json.loads(destination.read_text())
    assert list(artifact["identities_by_kind"]["order"].values()) == [owned]
    assert artifact["cleanup_failures"] == ["GoogleAdsServerFault"]
    network = retained[0]
    network.action("OrderService", "performOrderAction", "ArchiveOrders", f"id = {owned[0]}")
    (archived,) = network.select("OrderService", "getOrdersByStatement", f"id = {owned[0]}")
    assert archived["isArchived"] is True


@pytest.mark.parametrize("restricted", [False, True], ids=["generic-off", "observed-network"])
@pytest.mark.parametrize("operation", ["createLineItems", "updateLineItems"])
def test_price_priority_refusal_is_an_explicit_finite_network_profile(restricted: bool, operation: str) -> None:
    from tests.helpers.gam_contract import GamContract, fault_errors

    network = GamContract(live=False)
    payload = network.line_payload({"id": 123}, "profile-control", priority=12)
    client = stub_gam_client(price_priority_refusals=(11, 14) if restricted else ())
    service = client.GetService("LineItemService")
    (created,) = service.createLineItems([payload])
    requested = {**(created if operation == "updateLineItems" else payload), "priority": 11}
    call = getattr(service, operation)
    if restricted:
        with pytest.raises(GoogleAdsServerFault) as caught:
            call([requested])
        assert [(error["type"], error["reason"], error["fieldPath"]) for error in fault_errors(caught.value)] == [
            ("LineItemError", "INVALID_PRIORITY_FOR_LINE_ITEM_TYPE", "lineItem[0].priority")
        ]
    else:
        (accepted,) = call([requested])
        assert accepted["priority"] == 11


@pytest.mark.parametrize("code", [None, "UniqueError.OTHER", "UniqueError.NOT_UNIQUE"])
def test_reasonless_unique_error_preserves_declared_fields_and_grades_exact_code(code: str | None) -> None:
    from tests.helpers.gam_contract import fault_errors, is_unique_order_name_error
    from tests.helpers.gam_wsdl import _render_fault

    fault = _render_fault(
        "OrderService", "UniqueError", {"errorString": code, "fieldPath": "[0].name", "trigger": "owned"}
    )
    (error,) = fault_errors(fault)
    assert "reason" not in error
    assert error == {"type": "UniqueError", "fieldPath": "[0].name", "trigger": "owned", "errorString": code}
    assert is_unique_order_name_error(error) is (code == "UniqueError.NOT_UNIQUE")


@pytest.mark.parametrize("profile", [False, True], ids=["generic-off", "observed-network"])
def test_duplicate_order_profile_is_scoped_to_name_and_advertiser(profile: bool) -> None:
    from tests.helpers.gam_contract import fault_errors, is_unique_order_name_error

    client = stub_gam_client(refuse_duplicate_orders=profile)
    service = client.GetService("OrderService")
    original = {"name": "owned", "advertiserId": 123}
    service.createOrders([original])
    # Outside the observed key, the generic fixture remains unrestricted; this
    # is not evidence that a different advertiser's real network accepts it.
    service.createOrders([{**original, "advertiserId": 456}])
    service.createOrders([{**original, "name": "different"}])
    if profile:
        with pytest.raises(GoogleAdsServerFault) as caught:
            service.createOrders([original])
        (error,) = fault_errors(caught.value)
        assert is_unique_order_name_error(error)
        assert error["fieldPath"] == "[0].name" and error["trigger"] == "owned"
    else:
        service.createOrders([original])


def test_observer_retains_both_ids_when_a_generic_reply_reuses_a_natural_key() -> None:
    from tests.helpers.gam_contract import GamContract

    network = GamContract(live=False)
    # Generic external replies grade bookkeeping, not a vendor duplicate-name law.
    network.client = stub_gam_client()
    first = network.order("same-key")
    second = network.order("same-key")
    assert first["id"] != second["id"]
    assert network.identities["order"][str(first["name"])] == [str(first["id"]), str(second["id"])]
