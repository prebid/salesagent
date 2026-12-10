"""One operation sequence and expectation for a configured GAM and its stand-in.

This is vendor SOAP conformance, ungraded by AdCP. Candidate historical rules
are graded on the selected API before becoming stand-in behavior. Artifacts keep
raw send order; no blanket array sorting or global ID rewriting is performed.
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import re
import time
from calendar import monthrange
from collections import Counter
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib.metadata import version
from pathlib import Path
from typing import Protocol, runtime_checkable
from urllib.parse import parse_qsl, urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

from googleads import ad_manager
from googleads.errors import GoogleAdsServerFault
from zeep.helpers import serialize_object

from scripts.audit.compare_payloads import value_differences
from src.adapters.gam.utils.formatters import format_datetime_for_gam
from src.adapters.gam_orders_discovery import safe_parse_gam_datetime
from src.adapters.gam_reporting_service import GAMReportingService
from src.core.security.outbound_http import send
from tests.factories.creative_asset import html5_zip_bundle
from tests.harness.gam_network import ConfiguredGamNetwork, configured_network, line_item_payload
from tests.helpers.gam_client import (
    STAND_IN_NETWORK_CODE,
    STAND_IN_NETWORK_TIME_ZONE,
    GamReferenceProfile,
    SoapObject,
    _bound,
    _utc_now,
    serve_gam_report,
    stub_gam_client,
)
from tests.helpers.gam_wsdl import selected_version

LICA = "LineItemCreativeAssociationService"
# v202608 accepted both hosts without DNS records (Cassini b5a0c309).
UNRESOLVED_CLICK_URLS = (
    "https://sa-contract-2b9b553790fe4b0d8c93.prebid.org/",
    "https://sa-contract-015645fe7700443d955e29a9b98607f7.com/",
)


def entity_kind(service: str, operation: str) -> str | None:
    """The shared entity inventory; operation support remains MODELED_OPERATIONS."""
    if service == "CustomTargetingService":
        return "targeting-key" if "Key" in operation else "targeting-value"
    return {
        "OrderService": "order",
        "LineItemService": "line-item",
        "CreativeService": "creative",
        "UserService": "user",
        "NetworkService": "network",
        LICA: "association",
    }.get(service)


def plain(value: object) -> object:
    """Copy SDK values without dropping fields, reordering arrays or rewriting IDs."""
    if isinstance(value, Mapping):
        return {str(key): plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [plain(item) for item in value]
    if getattr(value, "_xsd_type", None) is not None:
        return plain(serialize_object(value))
    return deepcopy(value)


def record(value: object) -> dict[str, object]:
    result = plain(value)
    assert isinstance(result, dict), f"expected SOAP record, got {type(result).__name__}"
    return result


def rows(value: object) -> list[dict[str, object]]:
    result = plain(value)
    assert isinstance(result, list), f"expected SOAP array, got {type(result).__name__}"
    return [record(item) for item in result]


def fault_errors(fault: GoogleAdsServerFault) -> list[dict[str, object]]:
    """Only typed vendor error fields, never raw XML, headers or credential material."""
    return [
        {
            "type": error._xsd_type.name,
            **{key: plain(error[key]) for key in ("reason", "fieldPath", "trigger", "errorString") if key in error},
        }
        for error in fault.errors
    ]


def is_unique_order_name_error(error: Mapping[str, object]) -> bool:
    return error.get("type") == "UniqueError" and error.get("errorString") == "UniqueError.NOT_UNIQUE"


@runtime_checkable
class SoapValue(Protocol):
    """The native mutable value surface implemented by both Zeep and dict replies."""

    def __getitem__(self, key: str) -> object: ...
    def __setitem__(self, key: str, value: object) -> None: ...


def mutable_soap_value(value: object) -> SoapValue:
    assert isinstance(value, SoapValue), "expected a native mutable SDK/mapping value"
    return value


def one_native_row(value: object) -> SoapValue:
    assert isinstance(value, list) and len(value) == 1, "expected one native SDK/mapping row"
    return mutable_soap_value(value[0])


class GamContract:
    """A per-case network owner and SDK send recorder; expectations live outside it."""

    def __init__(
        self,
        *,
        live: bool,
        reference_profile: GamReferenceProfile | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.live = live
        self.events: list[dict[str, object]] = []
        self._restore: list[Callable[[], None]] = []
        self._cleanup: list[Callable[[], None]] = []
        self._services: dict[str, object] = {}
        self._report_body: bytes | None = None
        self.identities: dict[str, dict[str, list[str]]] = {}
        self.owner = ConfiguredGamNetwork(configured_network()) if live else None
        # Finite configured-network observations in 12fe328f, not a global GAM law.
        price_priority_refusals = (11, 14)
        self.client = (
            None
            if live
            else stub_gam_client(
                all_networks=(SoapObject(networkCode=STAND_IN_NETWORK_CODE),),
                reference_profile=reference_profile,
                clock=clock,
                price_priority_refusals=price_priority_refusals,
                refuse_duplicate_orders=True,
            )
        )
        self.prefix = self.owner.prefix if self.owner else f"sa-contract-{uuid4().hex[:12]}"
        self.advertiser_id = self.owner.network.advertiser_id if self.owner else "3000001"
        self.ad_unit_id = self.owner.network.ad_unit_ids[0] if self.owner else "2190001"
        self.trafficker_id = self.owner.trafficker_id if self.owner else "2000009"
        self.time_zone = self.owner._time_zone if self.owner else STAND_IN_NETWORK_TIME_ZONE
        self.currency = self.owner._currency if self.owner else "USD"
        if reference_profile is not None:
            assert not live, "directory settings configure the replay network only"
            self.time_zone = reference_profile.network["timeZone"]
            self.currency = reference_profile.network["currencyCode"]
        self.metadata: dict[str, object] = {
            "googleads": version("googleads"),
            "api": selected_version(),
            "backend": "live" if live else "stand-in",
            "observed_profile": {"price_priority_refusals": price_priority_refusals, "receipt": "12fe328f"},
            "observed_order_profile": {"duplicate_key": ["name", "advertiserId"], "receipt": "b9a59d93"},
        }

    def service(self, name: str) -> object:
        if name not in self._services:
            if self.owner:
                service = self.owner._service(name)
            else:
                assert self.client is not None
                service = self.client.GetService(name)
            if self.live:
                # This is the SDK send seam, after argument packing and before
                # Zeep invokes SOAP. Later server readback cannot prove send order.
                original = service._PackArguments

                def capture(operation: str, args: tuple[object, ...]) -> object:
                    request = plain(args)
                    packed = original(operation, args)
                    self.events.append(
                        {
                            "phase": "send",
                            "service": name,
                            "operation": operation,
                            "request": request,
                            "packed": plain(packed),
                        }
                    )
                    return packed

                service._PackArguments = capture
                self._restore.append(lambda: setattr(service, "_PackArguments", original))
                assert service._GetBindingNamespace().endswith("/" + selected_version())
                self.metadata[name] = {"namespace": service._GetBindingNamespace()}
            self._services[name] = service
        return self._services[name]

    def call(self, service: str, operation: str, *args: object) -> object:
        if not self.live:
            self.events.append({"phase": "send", "service": service, "operation": operation, "request": plain(args)})
        try:
            result = getattr(self.service(service), operation)(*args)
        except GoogleAdsServerFault as fault:
            self.events.append(
                {"phase": "fault", "service": service, "operation": operation, "errors": fault_errors(fault)}
            )
            raise
        if operation.startswith("create") and service != "ReportService":
            kind = entity_kind(service, operation)
            assert kind is not None, "created entity has no declared identity kind"
            for item in rows(result):
                if kind == "association":
                    # No invented association ID and no cross-kind numeric rewrite.
                    natural = (
                        self.logical_name("line-item", item["lineItemId"])
                        + "/"
                        + self.logical_name("creative", item["creativeId"])
                    )
                    identifier = natural
                else:
                    natural = str(item["name"])
                    if kind == "targeting-value":
                        natural = self.logical_name("targeting-key", item["customTargetingKeyId"]) + "/" + natural
                    identifier = str(item["id"])
                # Duplicate natural keys are an ambiguity to retain, not an earlier
                # identity to overwrite or a reason to invent a positional key.
                self.identities.setdefault(kind, {}).setdefault(natural, []).append(identifier)
        response = plain(result)
        if service == "ReportService" and operation == "getReportDownloadURL":
            # Signed download tokens are ephemeral credentials, not contract evidence.
            assert isinstance(result, str)
            response = {"download_host": urlsplit(result).hostname}
        self.events.append({"phase": "reply", "service": service, "operation": operation, "response": response})
        return result

    def logical_name(self, kind: str, identifier: object) -> str:
        names = [name for name, actual in self.identities.get(kind, {}).items() if str(identifier) in actual]
        assert len(names) == 1, f"case has no unique {kind} natural key for its reference"
        return names[0]

    def create(self, service: str, operation: str, payload: dict[str, object]) -> dict[str, object]:
        (created,) = rows(self.call(service, operation, [payload]))
        return created

    def select(self, service: str, operation: str, where: str) -> list[dict[str, object]]:
        statement = ad_manager.StatementBuilder().Where(where).ToStatement()
        page = record(self.call(service, operation, statement))
        return rows(page.get("results") or [])

    def order(self, name: str = "order", **overrides: object) -> dict[str, object]:
        return self.create(
            "OrderService",
            "createOrders",
            {
                "name": f"{self.prefix} {name}",
                "advertiserId": self.advertiser_id,
                "traffickerId": self.trafficker_id,
                **overrides,
            },
        )

    def line(
        self, order: dict[str, object], name: str = "line", *, omit: tuple[str, ...] = (), **overrides: object
    ) -> dict[str, object]:
        return self.create("LineItemService", "createLineItems", self.line_payload(order, name, omit=omit, **overrides))

    def line_payload(
        self, order: dict[str, object], name: str, *, omit: tuple[str, ...] = (), **overrides: object
    ) -> dict[str, object]:
        """The existing line input, shared by singleton and actual batch sends."""
        order_id = order["id"]
        assert isinstance(order_id, (str, int))
        payload = line_item_payload(
            name=f"{self.prefix} {name}",
            order_id=order_id,
            ad_unit_id=self.ad_unit_id,
            currency=self.currency,
            time_zone=self.time_zone,
            end=datetime.now(ZoneInfo(self.time_zone)) + timedelta(days=30),
        )
        for key in omit:
            payload.pop(key)
        payload.update(overrides)
        return payload

    def image_payload(self, name: str = "image") -> dict[str, object]:
        return {
            "xsi_type": "ImageRedirectCreative",
            "name": f"{self.prefix} {name}",
            "advertiserId": self.advertiser_id,
            "size": {"width": 300, "height": 250},
            "imageUrl": "https://cdn.example.com/banner-300x250.png",
            "destinationUrl": "https://prebid.org/",
        }

    def image(self, name: str = "image") -> dict[str, object]:
        return self.create("CreativeService", "createCreatives", self.image_payload(name))

    def action(self, service: str, operation: str, kind: str, where: str) -> dict[str, object]:
        return record(
            self.call(service, operation, {"xsi_type": kind}, ad_manager.StatementBuilder().Where(where).ToStatement())
        )

    def refuses(self, service: str, operation: str, args: tuple[object, ...], reason: str) -> dict[str, object]:
        try:
            self.call(service, operation, *args)
        except GoogleAdsServerFault as fault:
            errors = fault_errors(fault)
            assert errors, "vendor fault has no parsed ApiErrors"
            assert [f"{error['type']}.{error['reason']}" for error in errors] == [reason], errors
            return errors[0]
        else:
            raise AssertionError(f"expected vendor refusal {reason}")

    def targeting_key(self) -> dict[str, object]:
        # GAM limits key.name to10 characters; the full run owner is displayName.
        name = "sa" + self.prefix.replace("-", "")[-8:]
        key = self.create(
            "CustomTargetingService",
            "createCustomTargetingKeys",
            {"name": name, "displayName": f"{self.prefix} targeting key", "type": "PREDEFINED"},
        )

        def cleanup() -> None:
            (held,) = self.select("CustomTargetingService", "getCustomTargetingKeysByStatement", f"id = {key['id']}")
            assert held["name"] == name and held["displayName"] == f"{self.prefix} targeting key", (
                "refuse cleanup of an unowned key"
            )
            values = self.select(
                "CustomTargetingService", "getCustomTargetingValuesByStatement", f"customTargetingKeyId = {key['id']}"
            )
            if values:
                ids = ",".join(str(value["id"]) for value in values)
                self.action(
                    "CustomTargetingService",
                    "performCustomTargetingValueAction",
                    "DeleteCustomTargetingValues",
                    f"customTargetingKeyId = {key['id']} AND id IN ({ids})",
                )
            after_values = self.select(
                "CustomTargetingService", "getCustomTargetingValuesByStatement", f"customTargetingKeyId = {key['id']}"
            )
            assert not after_values or all(value.get("status") == "INACTIVE" for value in after_values), (
                "owned values remain active after deletion"
            )
            self.action(
                "CustomTargetingService",
                "performCustomTargetingKeyAction",
                "DeleteCustomTargetingKeys",
                f"id = {key['id']}",
            )
            after = self.select("CustomTargetingService", "getCustomTargetingKeysByStatement", f"id = {key['id']}")
            assert not after or all(item.get("status") == "INACTIVE" for item in after), (
                "owned key remains active after deletion"
            )

        self._cleanup.append(cleanup)  # Register immediately; also runs after partial setup failure.
        return key

    def report_query(self, order_id: object, day: datetime) -> dict[str, object]:
        client = self.owner._manager.get_client() if self.owner else self.client
        assert client is not None
        reporter = GAMReportingService(client, network_timezone=self.time_zone)
        if not self.live and self._report_body is None:
            assert self.client is not None
            self._report_body = serve_gam_report(self.client).content
        return record(
            reporter._build_report_query(["DATE", "ORDER_ID", "LINE_ITEM_ID"], day, day, order_id=str(order_id))
        )

    def report_bytes(self, url: str) -> bytes:
        if self.live:
            return send(url, method="GET", max_attempts=1).content
        assert self._report_body is not None, "explicit empty-report mode must be bound before download"
        return self._report_body

    def close(self, destination: Path) -> None:
        failures: list[BaseException] = []
        for cleanup in reversed(self._cleanup):
            try:
                cleanup()
            except BaseException as failure:
                failures.append(failure)
        try:
            if self.owner:
                self.owner.archive()
        except BaseException as failure:
            failures.append(failure)
        finally:
            for restore in reversed(self._restore):
                restore()
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(
                json.dumps(
                    {
                        "metadata": self.metadata,
                        "identities_by_kind": self.identities,
                        "events": self.events,
                        "cleanup_failures": [type(failure).__name__ for failure in failures],
                    },
                    indent=2,
                    default=str,
                )
                + "\n"
            )
        if failures:
            raise BaseExceptionGroup("owned GAM resource cleanup failed", failures)


def seed_urls(network: GamContract) -> None:
    network.image("control")
    for index, url in enumerate(UNRESOLVED_CLICK_URLS):
        payload = {**network.image_payload(f"unresolved-{index}"), "destinationUrl": url}
        creative = network.create("CreativeService", "createCreatives", payload)
        assert creative["destinationUrl"] == url
    for index, url in enumerate(
        (
            "https://example.com/",
            "https://www.example.com/",
            "https://example.org/",
            "https://click.example.com/redirect?id=42",
            "https://landing.test/",
        )
    ):
        payload = {**network.image_payload(f"reserved-{index}"), "destinationUrl": url}
        network.refuses("CreativeService", "createCreatives", ([payload],), "InvalidUrlError.INVALID_FORMAT")


def seed_none_goal(network: GamContract) -> None:
    order = network.order()
    line = network.line(order, primaryGoal={"goalType": "NONE", "unitType": "IMPRESSIONS", "units": 35416})
    (held,) = network.select("LineItemService", "getLineItemsByStatement", f"id = {line['id']}")
    assert record(held["primaryGoal"])["units"] == -1
    control = network.line(
        order, "goal-control", primaryGoal={"goalType": "LIFETIME", "unitType": "IMPRESSIONS", "units": 35416}
    )
    assert record(control["primaryGoal"])["units"] == 35416


def seed_clickthrough(network: GamContract) -> None:
    network.image("control")
    for index, (url_type, url, reason) in enumerate(
        (
            ("NONE", None, "CreativeError.DESTINATION_URL_TYPE_NOT_SUPPORTED"),
            (None, None, "RequiredError.REQUIRED"),
            ("CLICK_TO_WEB", None, "RequiredError.REQUIRED"),
            (None, "", "RequiredError.REQUIRED"),
        )
    ):
        payload = network.image_payload(f"clickthrough-{index}")
        payload.pop("destinationUrl")
        if url is not None:
            payload["destinationUrl"] = url
        if url_type:
            payload["destinationUrlType"] = url_type
        network.refuses("CreativeService", "createCreatives", ([payload],), reason)


def seed_pause_resume(network: GamContract) -> None:
    order = network.order()
    line = network.line(order)
    assert line["status"] == "DRAFT"
    where = f"id = {line['id']}"
    statement = ad_manager.StatementBuilder().Where(where).ToStatement()
    for action in ("PauseLineItems", "ResumeLineItems"):
        network.refuses(
            "LineItemService",
            "performLineItemAction",
            ({"xsi_type": action}, statement),
            "LineItemOperationError.NOT_APPLICABLE",
        )
    (draft,) = network.select("LineItemService", "getLineItemsByStatement", where)
    assert draft["status"] == "DRAFT"
    network.action("OrderService", "performOrderAction", "ApproveAndOverbookOrders", f"id = {order['id']}")
    (approved,) = network.select("LineItemService", "getLineItemsByStatement", where)
    assert approved["status"] == "INACTIVE"
    network.action("LineItemService", "performLineItemAction", "PauseLineItems", where)
    network.refuses(
        "LineItemService",
        "performLineItemAction",
        ({"xsi_type": "ResumeLineItems"}, statement),
        "LineItemOperationError.HAS_NO_ACTIVE_CREATIVES",
    )
    (held,) = network.select("LineItemService", "getLineItemsByStatement", where)
    assert held["status"] == "PAUSED"
    creative = network.image()
    association = network.create(
        LICA, "createLineItemCreativeAssociations", {"lineItemId": line["id"], "creativeId": creative["id"]}
    )
    assert association["status"] == "ACTIVE"
    network.action("LineItemService", "performLineItemAction", "ResumeLineItems", where)
    (held,) = network.select("LineItemService", "getLineItemsByStatement", where)
    assert held["status"] == "READY"


def seed_association_sizes(network: GamContract) -> None:
    order = network.order()
    sizes = [{"width": 300, "height": 600}, {"width": 728, "height": 90}]
    line = network.line(order, creativePlaceholders=[{"size": size} for size in sizes])
    payload = network.image_payload()
    payload["size"] = sizes[0]
    creative = network.create("CreativeService", "createCreatives", payload)
    network.create(
        LICA,
        "createLineItemCreativeAssociations",
        {"lineItemId": line["id"], "creativeId": creative["id"], "sizes": sizes},
    )
    (held,) = network.select(
        LICA,
        "getLineItemCreativeAssociationsByStatement",
        f"lineItemId = {line['id']} AND creativeId = {creative['id']}",
    )
    assert "sizes" in held, "association readback lost its authored sizes"
    # Full replay also pairs these sizes by their declared dimensions; the raw order stays in the capture.
    assert all(size["isAspectRatio"] is False for size in rows(held["sizes"]))
    assert {(size["width"], size["height"]) for size in rows(held["sizes"])} == {(300, 600), (728, 90)}


def priority_storage(network: GamContract) -> None:
    """Isolate each candidate: a refusal must not suppress the next observation.

    Docs permit nondefaults only on certain networks. Actual v202608 observation
    79b155cf returned LineItemError.INVALID_PRIORITY_FOR_LINE_ITEM_TYPE for update14,
    rather than the documented PermissionError; do not relabel that vendor fact.
    """
    order = network.order()
    control = network.line(order, "priority-control", omit=("priority",))
    (held,) = network.select("LineItemService", "getLineItemsByStatement", f"id = {control['id']}")
    assert held["priority"] == 12
    allowed = {"LineItemError.INVALID_PRIORITY_FOR_LINE_ITEM_TYPE", "PermissionError.PERMISSION_DENIED"}
    for priority in (11, 14):
        try:
            created = network.line(order, f"priority-create-{priority}", priority=priority)
        except GoogleAdsServerFault as fault:
            errors = fault_errors(fault)
            assert errors and all(f"{error['type']}.{error['reason']}" in allowed for error in errors), errors
        else:
            (stored,) = network.select("LineItemService", "getLineItemsByStatement", f"id = {created['id']}")
            assert stored["priority"] == priority
        try:
            network.call("LineItemService", "updateLineItems", [{**held, "priority": priority}])
        except GoogleAdsServerFault as fault:
            errors = fault_errors(fault)
            assert errors and all(f"{error['type']}.{error['reason']}" in allowed for error in errors), errors
            expected = held["priority"]
        else:
            expected = priority
        (after,) = network.select("LineItemService", "getLineItemsByStatement", f"id = {control['id']}")
        assert after["priority"] == expected
        held = after


def create_and_snapshot(network: GamContract) -> None:
    payload = network.image_payload()
    before = deepcopy(payload)
    native = one_native_row(network.call("CreativeService", "createCreatives", [payload]))
    created = record(native)
    assert created["name"] == payload["name"]
    assert isinstance(created["id"], (str, int))
    size = mutable_soap_value(payload["size"])
    size["width"] = 999
    assert size["width"] == 999, "native request mutation was not applied"
    reply_size = mutable_soap_value(native["size"])
    reply_size["height"] = 999
    assert reply_size["height"] == 999, "native reply mutation was not applied"
    (held,) = network.select("CreativeService", "getCreativesByStatement", f"id = {created['id']}")
    assert record(held["size"])["width"] == record(before["size"])["width"]
    assert record(held["size"])["height"] == record(before["size"])["height"]
    assert held["name"] == before["name"]
    # The original send is independent of request and response mutation.
    sent = [event for event in network.events if event["phase"] == "send" and event["operation"] == "createCreatives"]
    request = sent[0]["request"]
    assert isinstance(request, list)
    assert rows(request[0])[0] == before


def filtered_pages(network: GamContract) -> None:
    order = network.order()
    other = network.order("other-order")
    first = network.line(order, "first")
    second = network.line(other, "second")
    assert [
        item["id"] for item in network.select("LineItemService", "getLineItemsByStatement", f"orderId = {order['id']}")
    ] == [first["id"]]
    assert network.select("LineItemService", "getLineItemsByStatement", "id = -1") == []
    statement = (
        ad_manager.StatementBuilder().Where(f"id IN ({first['id']},{second['id']})").OrderBy("id", ascending=True)
    )
    statement.limit = 1
    page = record(network.call("LineItemService", "getLineItemsByStatement", statement.ToStatement()))
    assert len(rows(page["results"])) == 1
    assert page["totalResultSetSize"] == 2
    statement.offset = 1
    next_page = record(network.call("LineItemService", "getLineItemsByStatement", statement.ToStatement()))
    assert len(rows(next_page["results"])) == 1
    assert rows(next_page["results"])[0]["id"] != rows(page["results"])[0]["id"]


def placeholder_readback(network: GamContract) -> None:
    order = network.order()
    sizes = [{"width": 300, "height": 600}, {"width": 728, "height": 90}, {"width": 300, "height": 250}]
    line = network.line(order, creativePlaceholders=[{"size": size} for size in sizes])
    where = f"id = {line['id']}"
    (first,) = network.select("LineItemService", "getLineItemsByStatement", where)
    (second,) = network.select("LineItemService", "getLineItemsByStatement", where)
    # Actual v202608 consecutive reads can reorder this field (raw run5d543b2a).
    # Only this case compares authored size multiplicities; other arrays stay ordered.
    expected = Counter((size["width"], size["height"]) for size in sizes)
    for item in (first, second):
        actual = Counter(
            (record(placeholder["size"])["width"], record(placeholder["size"])["height"])
            for placeholder in rows(item["creativePlaceholders"])
        )
        assert actual == expected


def native_template_placeholder(network: GamContract) -> None:
    """A template belongs on a NATIVE slot, including a format's own override."""
    order = network.order()
    template = int(network.owner.hold_template(template_id="12345678")) if network.owner else 12345678
    slot = {"size": {"width": 1, "height": 1}, "creativeTemplateId": template}
    rectangle = {"width": 300, "height": 250}
    for fields, trigger in (
        ({}, "(1)1x1"),
        ({"creativeSizeType": "PIXEL"}, "(1)1x1"),
        ({"creativeSizeType": "PIXEL", "expectedCreativeCount": 2, "size": rectangle}, "(2)300x250"),
    ):
        line = network.line_payload(order, "refused", creativePlaceholders=[{**slot, **fields}])
        reason = "LineItemError.CANNOT_HAVE_CREATIVE_TEMPLATE"
        error = network.refuses("LineItemService", "createLineItems", ([line],), reason)
        assert error["fieldPath"] == "lineItem[0].creativePlaceholders"
        assert error["errorString"] == reason
        assert error["trigger"] == trigger

    line = network.line(order, "native", creativePlaceholders=[{**slot, "creativeSizeType": "NATIVE"}])
    (held,) = network.select("LineItemService", "getLineItemsByStatement", f"id = {line['id']}")
    for result in (line, held):
        (placeholder,) = rows(result["creativePlaceholders"])
        assert placeholder["creativeSizeType"] == "NATIVE"
        assert placeholder["creativeTemplateId"] == template


def order_action_counts(network: GamContract) -> None:
    order = network.order()
    other = network.order("other")
    assert (
        network.action("OrderService", "performOrderAction", "ApproveAndOverbookOrders", f"id = {order['id']}")[
            "numChanges"
        ]
        == 1
    )
    (approved,) = network.select("OrderService", "getOrdersByStatement", f"id = {order['id']}")
    (untouched,) = network.select("OrderService", "getOrdersByStatement", f"id = {other['id']}")
    assert approved["status"] == "APPROVED"
    assert untouched["status"] == "DRAFT"
    assert network.action("OrderService", "performOrderAction", "ArchiveOrders", "id = -1")["numChanges"] == 0
    line = network.line(order, "archive-control")
    assert line["status"] == "INACTIVE"
    assert (
        network.action("LineItemService", "performLineItemAction", "ArchiveLineItems", f"id = {line['id']}")[
            "numChanges"
        ]
        == 1
    )
    (archived_line,) = network.select("LineItemService", "getLineItemsByStatement", f"id = {line['id']}")
    assert archived_line["isArchived"] is True
    assert archived_line["status"] == "PAUSED"
    assert (
        network.action("OrderService", "performOrderAction", "ArchiveOrders", f"id = {order['id']}")["numChanges"] == 1
    )
    (archived_order,) = network.select("OrderService", "getOrdersByStatement", f"id = {order['id']}")
    assert archived_order["isArchived"] is True


def network_discovery(network: GamContract) -> None:
    current = record(network.call("NetworkService", "getCurrentNetwork"))
    available = rows(network.call("NetworkService", "getAllNetworks"))
    assert [row["networkCode"] for row in available].count(current["networkCode"]) == 1


def calculated_booking_fields(network: GamContract) -> None:
    # The approved-order buyer scenario sent both fields. The selected GAM API
    # calculated the empty order's budget and the new line's initial status.
    order = network.order(totalBudget={"currencyCode": network.currency, "microAmount": 5_000_000_000})
    line = network.line(order, status="READY")
    # The order and its line have no deliveries or reservations at creation.
    # Derive the parent name, actor and currency from this case's own fixture.
    zero_money = {"currencyCode": network.currency, "microAmount": 0}
    expected_order = {
        "totalBudget": zero_money,
        "currencyCode": network.currency,
        "creatorId": int(network.trafficker_id),
        "externalOrderId": 0,
        "isArchived": False,
        "isProgrammatic": False,
        "totalClicksDelivered": 0,
        "totalImpressionsDelivered": 0,
    }
    expected_line = {
        "status": "DRAFT",
        "orderName": order["name"],
        "reservationStatus": "UNRESERVED",
        "isArchived": False,
        "autoExtensionDays": 0,
        "budget": zero_money,
        "valueCostPerUnit": zero_money,
    }
    for returned, expected in ((order, expected_order), (line, expected_line)):
        differences = value_differences(expected, {key: returned[key] for key in expected if key in returned})
        assert not differences, differences


def booked_display_line_defaults(network: GamContract) -> None:
    """Compare the booked display line and the later read, each against GAM's observed defaults."""
    order = network.order()
    requested_size = {"width": 300, "height": 250}
    payload = network.line_payload(order, "display", creativePlaceholders=[{"size": requested_size}])
    # Choose the future start and end independently, as the real booking does.
    end = datetime.now(ZoneInfo(network.time_zone)) + timedelta(days=30)
    payload["startDateTime"] = format_datetime_for_gam(end - timedelta(days=29), network.time_zone)
    payload.pop("startDateTimeType")
    line = network.create("LineItemService", "createLineItems", payload)
    network.action("OrderService", "performOrderAction", "ApproveAndOverbookOrders", f"id = {order['id']}")
    (held,) = network.select("LineItemService", "getLineItemsByStatement", f"id = {line['id']}")
    _assert_booked_display(line, held, requested_size, rate="FRONTLOADED")


def _assert_booked_display(
    line: dict[str, object], held: dict[str, object], requested_size: dict[str, int], *, rate: str
) -> None:
    fixture = Path(__file__).resolve().parents[1] / "fixtures/gam_contracts/booked-display-line-defaults.json"
    defaults = json.loads(fixture.read_text())
    defaults["deliveryRateType"] = rate
    for result in (line, held):
        # The native Body contains an empty xsd:string. Zeep exposes that
        # element as None, while the independent wire renderer needs "" to emit it.
        assert result["webPropertyCode"] in (None, "")
        differences = value_differences(defaults, {key: result[key] for key in defaults if key in result})
        assert not differences, differences
        (placeholder,) = rows(result["creativePlaceholders"])
        assert record(placeholder["size"]) == {**requested_size, "isAspectRatio": False}
        assert placeholder["expectedCreativeCount"] == 1
        assert placeholder["creativeSizeType"] == "PIXEL"
        assert placeholder["isAmpOnly"] is False
    _assert_read_line_stats(line, held)


def _assert_read_line_stats(line: dict[str, object], held: dict[str, object]) -> None:
    assert line.get("stats") is None
    assert record(held["stats"]) == {
        "impressionsDelivered": 0,
        "clicksDelivered": 0,
        "videoCompletionsDelivered": 0,
        "videoStartsDelivered": 0,
        "viewableImpressionsDelivered": 0,
    }


def booked_standard_lines(network: GamContract) -> None:
    """The manual booking keeps each CPM line budget and the order's own calculated budget."""
    order = network.order()
    now = datetime.now(UTC)
    start = format_datetime_for_gam(now + timedelta(days=1), network.time_zone)
    end = format_datetime_for_gam(now + timedelta(days=15), network.time_zone)
    size = {"width": 300, "height": 250}
    cases = ((20_000_000, 30_000, 600_000_000), (12_000_000, 35_000, 420_000_000))
    lines = []
    for rate, units, budget in cases:
        line = network.line(
            order,
            f"standard-{units}",
            omit=("startDateTimeType",),
            lineItemType="STANDARD",
            priority=8,
            startDateTime=start,
            endDateTime=end,
            deliveryRateType="EVENLY",
            costPerUnit={"currencyCode": network.currency, "microAmount": rate},
            primaryGoal={"goalType": "LIFETIME", "unitType": "IMPRESSIONS", "units": units},
            creativePlaceholders=[{"size": size}],
        )
        lines.append(line)
        assert line["status"] == "DRAFT" and line["reservationStatus"] == "UNRESERVED"
        assert line["orderName"] == order["name"]
        assert record(line["budget"]) == {"currencyCode": network.currency, "microAmount": budget}
        assert record(line["valueCostPerUnit"]) == {"currencyCode": network.currency, "microAmount": 0}
    where = f"id = {order['id']}"

    def held_lines() -> dict[object, dict[str, object]]:
        statement = ad_manager.StatementBuilder().Where("orderId = :orderId").WithBindVariable("orderId", order["id"])
        page = record(network.call("LineItemService", "getLineItemsByStatement", statement.ToStatement()))
        assert page["startIndex"] == 0 and page["totalResultSetSize"] == len(lines)
        return {row["id"]: row for row in rows(page["results"])}

    network.action("OrderService", "performOrderAction", "ApproveAndOverbookOrders", where)
    held = held_lines()
    assert set(held) == {line["id"] for line in lines}
    for line in lines:
        item = held[line["id"]]
        assert item["status"] == "INACTIVE" and item["reservationStatus"] == "RESERVED"
        assert item["budget"] == line["budget"] and item["creationDateTime"] == line["creationDateTime"]
        _assert_booked_display(line, item, size, rate="EVENLY")
    (approved,) = network.select("OrderService", "getOrdersByStatement", where)
    assert approved["startDateTime"] == start and approved["endDateTime"] == end
    # The independent post-action order in 7cc6c24b held zero after both line budgets were reserved.
    assert record(approved["totalBudget"]) == {"currencyCode": network.currency, "microAmount": 0}
    repeated = network.action("OrderService", "performOrderAction", "ApproveAndOverbookOrders", where)
    assert repeated["numChanges"] == 1
    assert network.select("OrderService", "getOrdersByStatement", where) == [approved]
    assert held_lines() == held


def booked_daily_impressions(network: GamContract) -> None:
    """The daily CPM budget spans both calendar dates, including partial days."""
    order = network.order()
    start = (datetime.now(ZoneInfo(network.time_zone)) + timedelta(days=1)).replace(hour=18)
    end = (start + timedelta(days=11)).replace(hour=9)
    line = network.line(
        order,
        "daily-impressions",
        omit=("startDateTimeType",),
        startDateTime=format_datetime_for_gam(start, network.time_zone),
        endDateTime=format_datetime_for_gam(end, network.time_zone),
        costPerUnit={"currencyCode": network.currency, "microAmount": 4_000_000},
        primaryGoal={"goalType": "DAILY", "unitType": "IMPRESSIONS", "units": 12_727},
    )
    (held,) = network.select("LineItemService", "getLineItemsByStatement", f"id = {line['id']}")
    for result in (line, held):
        assert record(result["budget"]) == {"currencyCode": network.currency, "microAmount": 610_896_000}


def _booking_stamp(value: object, zone: str) -> datetime:
    fields = record(value)
    parsed = safe_parse_gam_datetime(fields)
    assert isinstance(parsed, datetime), "booking response lacks a complete GAM DateTime"
    instant = parsed.replace(tzinfo=ZoneInfo(zone))
    assert fields == format_datetime_for_gam(instant, zone)
    return instant


def immediate_line_and_location_directory(network: GamContract) -> None:
    """The native booking fixture sends IMMEDIATELY and GAM materializes a minute boundary."""
    order = network.order()
    geo = {"targetedLocations": [{"id": 2840}], "excludedLocations": [{"id": 21167}, {"id": 200803}]}
    targeting = {
        "inventoryTargeting": {"targetedAdUnits": [{"adUnitId": network.ad_unit_id, "includeDescendants": True}]},
        "geoTargeting": geo,
    }
    line = network.line(order, "immediate-location", targeting=targeting)
    (held,) = network.select("LineItemService", "getLineItemsByStatement", f"id = {line['id']}")
    _assert_read_line_stats(line, held)
    (draft,) = network.select("OrderService", "getOrdersByStatement", f"id = {order['id']}")
    assert draft["status"] == held["status"] == "DRAFT"
    for field in ("startDateTime", "endDateTime", "lastModifiedDateTime"):
        assert draft[field] == held[field] == line[field]
    for item in (line, held):
        stamp = _booking_stamp(item["creationDateTime"], network.time_zone)
        assert _booking_stamp(item["startDateTime"], network.time_zone) == (
            stamp.replace(second=0) + timedelta(minutes=2)
        )
        assert item["startDateTimeType"] == "USE_START_DATE_TIME"
        directory = record(record(item["targeting"])["geoTargeting"])
        (country,) = rows(directory["targetedLocations"])
        assert (country["id"], country["type"], country["displayName"]) == (2840, "COUNTRY", "United States")
        assert country.get("canonicalParentId") is None
        excluded = {
            item["id"]: (item["type"], item["canonicalParentId"], item["displayName"])
            for item in rows(directory["excludedLocations"])
        }
        assert excluded == {21167: ("STATE", 2840, "New York"), 200803: ("DMA_REGION", 21137, "Los Angeles CA")}


def booking_clock_and_flight(network: GamContract) -> None:
    """The write window comes from the test clock; no returned value supplies that clock."""
    zone = network.time_zone
    before_order = datetime.now(UTC).replace(microsecond=0)
    order = network.order()
    after_order = datetime.now(UTC)
    modified = _booking_stamp(order["lastModifiedDateTime"], zone)
    assert before_order <= modified <= after_order
    start = _booking_stamp(order["startDateTime"], zone)
    assert start == (modified + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    end = _booking_stamp(order["endDateTime"], zone)
    # The observed empty order spans one calendar year.
    assert (end.year, end.month, end.hour, end.minute, end.second) == (start.year + 1, start.month, start.hour, 0, 0)
    assert end.day == min(start.day, monthrange(end.year, end.month)[1])
    assert order["unlimitedEndDateTime"] is False
    assert order["lastModifiedByApp"] == "Prebid S"

    requested_start = format_datetime_for_gam(after_order + timedelta(days=1), zone)
    before_line = datetime.now(UTC).replace(microsecond=0)
    line = network.line(order, omit=("startDateTimeType",), startDateTime=requested_start)
    after_line = datetime.now(UTC)
    created = _booking_stamp(line["creationDateTime"], zone)
    assert before_line <= created <= after_line
    assert _booking_stamp(line["lastModifiedDateTime"], zone) == created
    assert line["lastModifiedByApp"] == order["lastModifiedByApp"]

    before_approval = datetime.now(UTC).replace(microsecond=0)
    network.action("OrderService", "performOrderAction", "ApproveAndOverbookOrders", f"id = {order['id']}")
    after_approval = datetime.now(UTC)
    (held_line,) = network.select("LineItemService", "getLineItemsByStatement", f"id = {line['id']}")
    (held_order,) = network.select("OrderService", "getOrdersByStatement", f"id = {order['id']}")
    for held in (held_line, held_order):
        assert before_approval <= _booking_stamp(held["lastModifiedDateTime"], zone) <= after_approval
        assert held["startDateTime"] == line["startDateTime"]
        assert held["endDateTime"] == line["endDateTime"]
    assert held_line["creationDateTime"] == line["creationDateTime"]


def identity_fields(network: GamContract) -> None:
    current = record(network.call("NetworkService", "getCurrentNetwork"))
    user = network.call("UserService", "getCurrentUser")
    values = record(user)
    assert str(values["id"]) == network.trafficker_id
    assert getattr(user, "id", None) == values["id"]
    assert not hasattr(user, "get")
    assert current["timeZone"] == network.time_zone
    assert current["currencyCode"] == network.currency
    assert current["networkCode"]
    # Native User and Network replies captured in 502ea included these fields.
    # Their concrete values belong to the configured account and network.
    for row, fields in (
        (
            values,
            {
                "id": int,
                "name": str,
                "email": str,
                "roleId": int,
                "roleName": str,
                "isActive": bool,
                "isServiceAccount": bool,
            },
        ),
        (
            current,
            {
                "id": int,
                "displayName": str,
                "networkCode": str,
                "propertyCode": str,
                "effectiveRootAdUnitId": str,
                "isTest": bool,
            },
        ),
    ):
        for field, expected_type in fields.items():
            assert type(row[field]) is expected_type, field


def creative_preview_fields(network: GamContract) -> None:
    """Live preview tokens can rotate between reads. The URL around them stays attributable."""
    current = record(network.call("NetworkService", "getCurrentNetwork"))
    created_at = datetime.now(UTC).replace(microsecond=0)
    creative = network.image("preview-image")
    written_by = datetime.now(UTC)
    (held,) = network.select("CreativeService", "getCreativesByStatement", f"id = {creative['id']}")
    for item in (creative, held):
        stamp = _booking_stamp(item["lastModifiedDateTime"], network.time_zone)
        assert created_at <= stamp <= written_by
        assert item["adBadgingEnabled"] is False
        assert item["selfDeclaredEuropeanUnionPoliticalContent"] is False
        assert item["destinationUrlType"] == "CLICK_TO_WEB"
        # GAM emits an empty altText element; Zeep exposes a present empty string as None.
        assert item["altText"] in ("", None)
        assert record(item["size"]) == {"width": 300, "height": 250, "isAspectRatio": False}
        preview = urlsplit(str(item["previewUrl"]))
        assert (preview.scheme, preview.netloc, preview.path, preview.fragment) == (
            "https",
            "partner.googleadservices.com",
            "/gampad/ads",
            "",
        )
        token, *parameters = parse_qsl(preview.query, keep_blank_values=True, strict_parsing=True)
        assert token[0] == "gct" and re.fullmatch(r"[A-Za-z0-9_-]+", token[1])
        assert parameters == [
            ("iu", str(current["networkCode"])),
            ("gdfp_req", "1"),
            ("height", "250"),
            ("width", "300"),
            ("impl", "ifr"),
            ("sfv", "1-0-46"),
        ]
    assert held["lastModifiedDateTime"] == creative["lastModifiedDateTime"]


def unassociated_creative_actions(network: GamContract) -> None:
    creative = network.image("unassociated")
    statement = (
        ad_manager.StatementBuilder().Where("creativeId = :creativeId").WithBindVariable("creativeId", creative["id"])
    ).ToStatement()
    for action in ("DeactivateLineItemCreativeAssociations", "ActivateLineItemCreativeAssociations"):
        page = record(network.call(LICA, "getLineItemCreativeAssociationsByStatement", statement))
        assert page["totalResultSetSize"] == page["startIndex"] == 0
        assert not page.get("results")
        result = record(network.call(LICA, "performLineItemCreativeAssociationAction", {"xsi_type": action}, statement))
        assert result["numChanges"] == 0


def association_serving_fields(network: GamContract) -> None:
    order = network.order()
    start = datetime.now(UTC) + timedelta(days=1)
    line = network.line(
        order, omit=("startDateTimeType",), startDateTime=format_datetime_for_gam(start, network.time_zone)
    )
    order_where = f"id = {order['id']}"
    line_where = f"id = {line['id']}"
    network.action("OrderService", "performOrderAction", "ApproveAndOverbookOrders", order_where)
    (unassociated,) = network.select("LineItemService", "getLineItemsByStatement", line_where)
    assert unassociated["status"] == "INACTIVE"
    creative = network.image()
    pair = {"lineItemId": line["id"], "creativeId": creative["id"]}
    before = datetime.now(UTC).replace(microsecond=0)
    created = network.create(LICA, "createLineItemCreativeAssociations", pair)
    after = datetime.now(UTC)
    (held,) = network.select(
        LICA,
        "getLineItemCreativeAssociationsByStatement",
        f"lineItemId = {line['id']} AND creativeId = {creative['id']}",
    )
    for item in (created, held):
        assert item["startDateTimeType"] == "USE_START_DATE_TIME"
        assert item["status"] == "ACTIVE"
        assert before <= _booking_stamp(item["lastModifiedDateTime"], network.time_zone) <= after
        assert all(item[key] == value for key, value in pair.items())
    assert held["lastModifiedDateTime"] == created["lastModifiedDateTime"]
    (associated,) = network.select("LineItemService", "getLineItemsByStatement", line_where)
    (approved,) = network.select("OrderService", "getOrdersByStatement", order_where)
    (image,) = network.select("CreativeService", "getCreativesByStatement", f"id = {creative['id']}")
    assert approved["status"] == "APPROVED" and associated["status"] == "READY"
    assert associated["lastModifiedDateTime"] == approved["lastModifiedDateTime"] == held["lastModifiedDateTime"]
    assert image["lastModifiedDateTime"] == creative["lastModifiedDateTime"]


def association_keys_and_actions(network: GamContract) -> None:
    order = network.order()
    first = network.line(order, "first")
    second = network.line(order, "second")
    creative = network.image()
    for line in (first, second):
        association = network.create(
            LICA, "createLineItemCreativeAssociations", {"lineItemId": line["id"], "creativeId": creative["id"]}
        )
        assert "id" not in association, "LICA identity is (lineItemId, creativeId)"
        assert association["status"] == "ACTIVE"
    try:
        network.call(
            LICA, "createLineItemCreativeAssociations", [{"lineItemId": first["id"], "creativeId": creative["id"]}]
        )
    except GoogleAdsServerFault as fault:
        assert fault_errors(fault), "a duplicate refusal must retain its typed vendor errors"
    duplicate_read = network.select(
        LICA,
        "getLineItemCreativeAssociationsByStatement",
        f"lineItemId = {first['id']} AND creativeId = {creative['id']}",
    )
    assert len(duplicate_read) == 1, "a duplicate request must not invent a second association identity"
    where = f"lineItemId = {first['id']} AND creativeId = {creative['id']}"
    assert (
        network.action(
            LICA, "performLineItemCreativeAssociationAction", "DeactivateLineItemCreativeAssociations", where
        )["numChanges"]
        == 1
    )
    (deactivated,) = network.select(LICA, "getLineItemCreativeAssociationsByStatement", where)
    assert deactivated["status"] == "INACTIVE"
    (untouched,) = network.select(
        LICA,
        "getLineItemCreativeAssociationsByStatement",
        f"lineItemId = {second['id']} AND creativeId = {creative['id']}",
    )
    assert untouched["status"] == "ACTIVE"
    assert (
        network.action(LICA, "performLineItemCreativeAssociationAction", "ActivateLineItemCreativeAssociations", where)[
            "numChanges"
        ]
        == 1
    )
    assert (
        network.action(
            LICA,
            "performLineItemCreativeAssociationAction",
            "ActivateLineItemCreativeAssociations",
            "lineItemId = -1 AND creativeId = -1",
        )["numChanges"]
        == 0
    )


def line_update_atomicity(network: GamContract) -> None:
    order = network.order()
    line = network.line(order)
    (held,) = network.select("LineItemService", "getLineItemsByStatement", f"id = {line['id']}")
    updated = {**held, "name": f"{network.prefix} changed", "status": "PAUSED"}
    network.call("LineItemService", "updateLineItems", [updated])
    (after,) = network.select("LineItemService", "getLineItemsByStatement", f"id = {line['id']}")
    assert after["name"] == updated["name"]
    assert after["status"] == held["status"], "status is readonly; actions own transitions"
    try:
        network.call(
            "LineItemService", "updateLineItems", [{**after, "name": f"{network.prefix} partial"}, {**after, "id": -1}]
        )
    except GoogleAdsServerFault as fault:
        assert fault_errors(fault), "unknown ID must produce a typed vendor fault"
    else:
        raise AssertionError("an unknown line-item ID was accepted")
    (unchanged,) = network.select("LineItemService", "getLineItemsByStatement", f"id = {line['id']}")
    assert unchanged["name"] == after["name"], "a refused batch must not partially update its valid prefix"


def creative_updates(network: GamContract) -> None:
    creative = network.image()
    payload = {
        **network.image_payload(),
        "id": creative["id"],
        "imageUrl": "https://cdn.example.com/banner-updated.png",
    }
    (updated,) = rows(network.call("CreativeService", "updateCreatives", [payload]))
    (held,) = network.select("CreativeService", "getCreativesByStatement", f"id = {creative['id']}")
    assert held["imageUrl"] == payload["imageUrl"]
    assert held["lastModifiedDateTime"] == updated["lastModifiedDateTime"]
    (repeated,) = rows(network.call("CreativeService", "updateCreatives", [payload]))
    (resent,) = network.select("CreativeService", "getCreativesByStatement", f"id = {creative['id']}")
    assert resent["imageUrl"] == payload["imageUrl"]
    assert repeated["lastModifiedDateTime"] == resent["lastModifiedDateTime"] == held["lastModifiedDateTime"]

    try:
        network.call("CreativeService", "updateCreatives", [{**payload, "size": {"width": 728, "height": 90}}])
    except GoogleAdsServerFault as fault:
        assert fault_errors(fault), "immutable-size refusal must produce a typed vendor fault"
    else:
        raise AssertionError("an existing creative's size changed")
    (unchanged,) = network.select("CreativeService", "getCreativesByStatement", f"id = {creative['id']}")
    for key in ("width", "height"):
        assert record(unchanged["size"])[key] == record(held["size"])[key]

    try:
        network.call(
            "CreativeService",
            "updateCreatives",
            [{**payload, "name": f"{network.prefix} partial-creative"}, {**payload, "id": -1}],
        )
    except GoogleAdsServerFault as fault:
        assert fault_errors(fault), "unknown creative ID must retain its typed vendor fault"
    else:
        raise AssertionError("unknown creative ID was accepted")
    (after_batch,) = network.select("CreativeService", "getCreativesByStatement", f"id = {creative['id']}")
    assert after_batch["name"] == held["name"], "a refused creative batch must be atomic"


def report_lifecycle(network: GamContract) -> None:
    """Newly owned orders have no yesterday delivery; synthetic spend stays injected-only."""
    day = datetime.now(ZoneInfo(network.time_zone)) - timedelta(days=1)
    job_ids: list[object] = []
    for name in ("report-one", "report-two"):
        order = network.order(name)
        query = network.report_query(order["id"], day)
        job = record(network.call("ReportService", "runReportJob", query))
        returned_query = record(job["reportQuery"])
        supplied_query = record(query["reportQuery"])
        for field in ("dimensions", "columns", "startDate", "endDate"):
            assert returned_query[field] == supplied_query[field]
        returned_statement = record(returned_query["statement"])
        supplied_statement = record(supplied_query["statement"])
        assert returned_statement["query"] == supplied_statement["query"]
        # xsi_type is an SDK packing directive; named bindings retain their actual values.
        assert _bound(returned_statement) == _bound(supplied_statement)
        assert job["id"] not in job_ids, "distinct report requests need distinct job identities"
        job_ids.append(job["id"])
        # ReportService is asynchronous. Keep each poll and fail at the measured bound.
        deadline = time.monotonic() + 120
        while True:
            status = network.call("ReportService", "getReportJobStatus", job["id"])
            assert status in ("IN_PROGRESS", "COMPLETED"), f"report terminated with {status}"
            if status == "COMPLETED":
                break
            assert time.monotonic() < deadline, "owned empty report did not complete within120s"
            time.sleep(5)
        url = network.call("ReportService", "getReportDownloadURL", job["id"], "CSV_DUMP")
        assert isinstance(url, str)
        body = network.report_bytes(url)
        text = gzip.decompress(body).decode() if body.startswith(b"\x1f\x8b") else body.decode()
        parsed = list(csv.DictReader(io.StringIO(text)))
        network.events.append({"phase": "parsed-report", "rows": parsed})
        assert parsed == [], "a newly created order cannot have delivered yesterday"


def custom_targeting_lookup(network: GamContract) -> None:
    key = network.targeting_key()
    payload = {"customTargetingKeyId": key["id"], "name": "sports", "displayName": "sports", "matchType": "EXACT"}
    created = network.create("CustomTargetingService", "createCustomTargetingValues", payload)
    for value, expected in (("sports", [created["id"]]), ("sports'news", []), ("news", [])):
        if "'" in value:
            # Preserve the actual rejected producer form as a separate observation.
            escaped = value.replace("'", "\\'")
            statement = (
                ad_manager.StatementBuilder()
                .Where(f"customTargetingKeyId = {key['id']} AND name = '{escaped}'")
                .ToStatement()
            )
            network.refuses(
                "CustomTargetingService",
                "getCustomTargetingValuesByStatement",
                (statement,),
                "PublisherQueryLanguageSyntaxError.UNPARSABLE",
            )
        statement = (
            ad_manager.StatementBuilder()
            .Where("customTargetingKeyId = :keyId AND name = :name")
            .WithBindVariable("keyId", int(str(key["id"])))
            .WithBindVariable("name", value)
            .ToStatement()
        )
        page = record(network.call("CustomTargetingService", "getCustomTargetingValuesByStatement", statement))
        assert [item["id"] for item in rows(page.get("results") or [])] == expected
    added = network.create(
        "CustomTargetingService", "createCustomTargetingValues", {**payload, "name": "news", "displayName": "news"}
    )
    found = network.select(
        "CustomTargetingService",
        "getCustomTargetingValuesByStatement",
        f"customTargetingKeyId = {key['id']} AND name = 'news'",
    )
    assert [item["id"] for item in found] == [added["id"]]


def creative_kinds_and_batch(network: GamContract) -> None:
    common = {"size": {"width": 300, "height": 250}}
    tag: dict[str, object] = {
        **common,
        "xsi_type": "ThirdPartyCreative",
        "advertiserId": network.advertiser_id,
        "name": f"{network.prefix} tag-control",
        "snippet": '<script src="https://prebid.org/contract-tag.js"></script>',
    }
    tag_reply = network.create("CreativeService", "createCreatives", tag)
    (held_tag,) = network.select("CreativeService", "getCreativesByStatement", f"id = {tag_reply['id']}")
    for creative in (tag_reply, held_tag):
        assert creative["expandedSnippet"] == tag["snippet"]
        assert creative["sslScanResult"] == "UNSCANNED"
        assert creative["sslManualOverride"] == "NO_OVERRIDE"
        assert creative["lockedOrientation"] == "FREE_ORIENTATION"
        assert creative["isSafeFrameCompatible"] is True
        assert creative["adBadgingEnabled"] is False
        assert creative["selfDeclaredEuropeanUnionPoliticalContent"] is False
    html5: dict[str, object] = {
        **common,
        "xsi_type": "Html5Creative",
        "advertiserId": network.advertiser_id,
        "name": f"{network.prefix} html5-control",
        "html5Asset": {"fileName": "contract.zip", "assetByteArray": html5_zip_bundle()},
    }
    uploaded = network.create("CreativeService", "createCreatives", html5)
    assert uploaded["name"] == html5["name"]
    (held_upload,) = network.select("CreativeService", "getCreativesByStatement", f"id = {uploaded['id']}")
    current = record(network.call("NetworkService", "getCurrentNetwork"))
    assert uploaded["overrideSize"] is False and held_upload["overrideSize"] is True
    for creative in (uploaded, held_upload):
        assert creative["adBadgingEnabled"] is True
        asset = record(creative["html5Asset"])
        assert asset.get("assetByteArray") is None and asset["fileSize"] == 2922
        assert asset["fileName"] == "contract.zip" and asset["imageDensity"] == "ONE_TO_ONE"
        assert asset["size"] == {"width": 1, "height": 1, "isAspectRatio": False}
        assert type(asset["assetId"]) is int and asset["assetId"] > 0
        url = urlsplit(str(asset["assetUrl"]))
        assert not url.scheme and url.netloc == "s0.2mdn.net" and not url.query and not url.fragment
        assert re.fullmatch(rf"/dfp/{current['id']}/{creative['advertiserId']}/[0-9]+/index\.html", url.path)
        preview = dict(parse_qsl(urlsplit(str(creative["previewUrl"])).query))
        assert (preview["width"], preview["height"]) == ("1", "1")
    assert held_upload["html5Asset"] == uploaded["html5Asset"]
    batch = [{**tag, "name": f"{network.prefix} batch-{index}"} for index in (1, 2)]
    answered = rows(network.call("CreativeService", "createCreatives", batch))
    assert {item["name"] for item in answered} == {item["name"] for item in batch}
    assert len({str(item["id"]) for item in answered}) == 2
    # Match natural names, never zip response order onto requests.
    supplied = {str(item["name"]): item for item in batch}
    for item in answered:
        (held,) = network.select("CreativeService", "getCreativesByStatement", f"id = {item['id']}")
        expected = supplied[str(held["name"])]
        assert held["snippet"] == expected["snippet"]
        for field in ("width", "height"):
            assert record(held["size"])[field] == record(expected["size"])[field]


def manual_association_update(network: GamContract) -> None:
    order = network.order()
    first = network.line(order, "manual-first", creativeRotationType="MANUAL")
    second = network.line(order, "manual-second", creativeRotationType="MANUAL")
    creative = network.image()
    for line, weight in ((first, 10), (second, 30)):
        network.create(
            LICA,
            "createLineItemCreativeAssociations",
            {"lineItemId": line["id"], "creativeId": creative["id"], "manualCreativeRotationWeight": weight},
        )
    update = {"lineItemId": first["id"], "creativeId": creative["id"], "manualCreativeRotationWeight": 70}
    before = datetime.now(UTC).replace(microsecond=0)
    (updated,) = rows(network.call(LICA, "updateLineItemCreativeAssociations", [update]))
    after = datetime.now(UTC)
    assert before <= _booking_stamp(updated["lastModifiedDateTime"], network.time_zone) <= after
    assert updated["startDateTimeType"] == "USE_START_DATE_TIME" and updated["status"] == "ACTIVE"
    first_where = f"lineItemId = {first['id']} AND creativeId = {creative['id']}"
    second_where = f"lineItemId = {second['id']} AND creativeId = {creative['id']}"
    (changed,) = network.select(LICA, "getLineItemCreativeAssociationsByStatement", first_where)
    (unchanged,) = network.select(LICA, "getLineItemCreativeAssociationsByStatement", second_where)
    assert changed["lastModifiedDateTime"] == updated["lastModifiedDateTime"]
    assert changed["manualCreativeRotationWeight"] == 70
    assert unchanged["manualCreativeRotationWeight"] == 30
    # Mutate the RAW SDK/mapping result, not record()/plain()'s defensive copy.
    page = network.call(
        LICA,
        "getLineItemCreativeAssociationsByStatement",
        ad_manager.StatementBuilder().Where(first_where).ToStatement(),
    )
    association = one_native_row(mutable_soap_value(page)["results"])
    association["manualCreativeRotationWeight"] = 999
    assert association["manualCreativeRotationWeight"] == 999, "raw-result mutation was not applied"
    (fresh,) = network.select(LICA, "getLineItemCreativeAssociationsByStatement", first_where)
    assert fresh["manualCreativeRotationWeight"] == 70, "caller mutation changed held association state"


def line_create_batches(network: GamContract) -> None:
    """Observe CREATE independently of UPDATE, matching by authored external keys."""
    order = network.order("create-batch")
    payloads = [
        network.line_payload(order, f"batch-{index}", externalId=f"{network.prefix}-package-{index}")
        for index in (1, 2)
    ]
    answered = rows(network.call("LineItemService", "createLineItems", payloads))
    expected = {str(item["externalId"]): item for item in payloads}
    assert len(answered) == 2 and len({str(item["id"]) for item in answered}) == 2
    assert {str(item["externalId"]) for item in answered} == set(expected)
    for item in answered:
        supplied = expected[str(item["externalId"])]
        assert item["name"] == supplied["name"] and str(item["orderId"]) == str(order["id"])
        (held,) = network.select(
            "LineItemService",
            "getLineItemsByStatement",
            f"orderId = {order['id']} AND externalId = '{item['externalId']}'",
        )
        assert held["id"] == item["id"]

    # Separate orders keep the two fault positions independently attributable.
    def observe_mixed_create(invalid_position: int) -> None:
        mixed_order = network.order(f"mixed-create-{invalid_position}")
        mixed = [
            network.line_payload(
                mixed_order,
                f"mixed-{invalid_position}-{index}",
                externalId=f"{network.prefix}-mixed-{invalid_position}-{index}",
                priority=11 if index == invalid_position else 12,
            )
            for index in (0, 1)
        ]
        errors: list[dict[str, object]] = []
        try:
            network.call("LineItemService", "createLineItems", mixed)
        except GoogleAdsServerFault as fault:
            errors = fault_errors(fault)
        # Always retain census before grading the candidate refusal/atomicity law.
        census = network.select("LineItemService", "getLineItemsByStatement", f"orderId = {mixed_order['id']}")
        by_key = [
            network.select(
                "LineItemService",
                "getLineItemsByStatement",
                f"orderId = {mixed_order['id']} AND externalId = '{item['externalId']}'",
            )
            for item in mixed
        ]
        assert [(error["type"], error["reason"], error["fieldPath"]) for error in errors] == [
            ("LineItemError", "INVALID_PRIORITY_FOR_LINE_ITEM_TYPE", f"lineItem[{invalid_position}].priority")
        ], errors
        authored = {str(item["externalId"]) for item in mixed}
        assert all(str(item["externalId"]) in authored for item in census)
        assert all(str(item["orderId"]) == str(mixed_order["id"]) for item in census)
        for index, page in enumerate(by_key):
            assert all(str(item["externalId"]) == str(mixed[index]["externalId"]) for item in page)
            assert all(str(item["orderId"]) == str(mixed_order["id"]) for item in page)
        assert {str(item["id"]) for page in by_key for item in page} == {str(item["id"]) for item in census}
        network.events.append({"phase": "mixed-create-census", "position": invalid_position, "atomicity": "ungraded"})

    failures: list[Exception] = []
    for invalid_position in (0, 1):
        try:
            observe_mixed_create(invalid_position)
        except Exception as failure:
            failures.append(failure)
    if failures:
        raise ExceptionGroup("mixed CREATE observations failed", failures)


def order_reconciliation(network: GamContract) -> None:
    """An explicitly lost reply, exact-key visibility, duplicate attempt and archive."""
    name = f"{network.prefix} reconcile"
    statement = (
        ad_manager.StatementBuilder()
        .Where("name = :name AND advertiserId = :advertiserId")
        .WithBindVariable("name", name)
        .WithBindVariable("advertiserId", int(network.advertiser_id))
        .ToStatement()
    )

    loss = TimeoutError("explicit post-success response-withholding control")

    def create_without_reply() -> None:
        network.order("reconcile")  # The underlying vendor create MUST return first.
        network.events.append({"phase": "injected-response-loss", "caller_received_reply": False})
        raise loss

    try:
        create_without_reply()
    except TimeoutError as failure:
        if failure is not loss:
            raise  # An actual transport failure is never this injected control.
        page = record(network.call("OrderService", "getOrdersByStatement", statement))
        (recovered,) = rows(page["results"])
    else:
        raise AssertionError("the response-loss control did not withhold the reply")
    assert recovered["name"] == name and str(recovered["advertiserId"]) == str(network.advertiser_id)
    creates = [event for event in network.events if event["phase"] == "send" and event["operation"] == "createOrders"]
    assert len(creates) == 1, "reconciliation replayed CREATE"
    network.order("different-name-control")
    wrong_advertiser = deepcopy(statement)
    wrong_advertiser["values"] = [
        {"key": "name", "value": {"value": name, "xsi_type": "TextValue"}},
        {"key": "advertiserId", "value": {"value": -1, "xsi_type": "NumberValue"}},
    ]
    absent = record(network.call("OrderService", "getOrdersByStatement", wrong_advertiser))
    assert not absent.get("results"), "exact-key lookup dropped its advertiser predicate"
    identifiers = {str(recovered["id"])}
    try:
        duplicate = network.order("reconcile")
    except GoogleAdsServerFault as fault:
        errors = fault_errors(fault)
        assert errors and all(is_unique_order_name_error(error) for error in errors)
        assert all(error["fieldPath"] == "[0].name" and error["trigger"] == name for error in errors)
    else:
        raise AssertionError(f"configured duplicate-name refusal was absent: {duplicate['id']}")
    found = rows(record(network.call("OrderService", "getOrdersByStatement", statement))["results"])
    assert {str(item["id"]) for item in found} == identifiers
    assert set(network.identities["order"][name]) == identifiers, "duplicate natural key lost an owned identity"
    network.action("OrderService", "performOrderAction", "ArchiveOrders", f"id = {recovered['id']}")
    after = rows(record(network.call("OrderService", "getOrdersByStatement", statement))["results"])
    assert {str(item["id"]) for item in after} == identifiers
    assert next(item for item in after if str(item["id"]) == str(recovered["id"]))["isArchived"] is True


def archive_with_unarchived_child(network: GamContract) -> None:
    order = network.order("archive-parent")
    other = network.order("archive-unrelated")
    child = network.line(order, "unarchived-child")
    (before,) = network.select("LineItemService", "getLineItemsByStatement", f"id = {child['id']}")
    assert not before.get("isArchived", False)
    first = network.action("OrderService", "performOrderAction", "ArchiveOrders", f"id = {order['id']}")
    assert first["numChanges"] == 1
    # Capture child and unrelated state before attempting the repeated action.
    (parent,) = network.select("OrderService", "getOrdersByStatement", f"id = {order['id']}")
    (held_child,) = network.select("LineItemService", "getLineItemsByStatement", f"id = {child['id']}")
    (unrelated,) = network.select("OrderService", "getOrdersByStatement", f"id = {other['id']}")
    assert parent["isArchived"] is True and not unrelated.get("isArchived", False)
    assert str(held_child["orderId"]) == str(order["id"])
    repeated = network.action("OrderService", "performOrderAction", "ArchiveOrders", f"id = {order['id']}")
    assert repeated["numChanges"] in (0, 1)  # Narrow this only after actual target observation.
    (still_archived,) = network.select("OrderService", "getOrdersByStatement", f"id = {order['id']}")
    assert still_archived["isArchived"] is True
    (child_after_repeat,) = network.select("LineItemService", "getLineItemsByStatement", f"id = {child['id']}")
    assert str(child_after_repeat["orderId"]) == str(order["id"])
    if held_child.get("isArchived", False):
        assert child_after_repeat["isArchived"] is True, "repeat archive reversed a child's archival"
    (unchanged,) = network.select("OrderService", "getOrdersByStatement", f"id = {other['id']}")
    assert unchanged["status"] == unrelated["status"] and not unchanged.get("isArchived", False)


@dataclass(frozen=True)
class ContractCase:
    id: str
    families: tuple[str, ...]
    execute: Callable[[GamContract], None]


CASES = (
    ContractCase("creative-preview-fields", ("G01", "G08"), creative_preview_fields),
    ContractCase("unassociated-creative-actions", ("G09", "G10"), unassociated_creative_actions),
    ContractCase("association-serving-fields", ("G09",), association_serving_fields),
    ContractCase("line-create-batches", ("G01", "G02", "G04"), line_create_batches),
    ContractCase("order-reconciliation", ("G01", "G02", "G05"), order_reconciliation),
    ContractCase("archive-unarchived-child", ("G05",), archive_with_unarchived_child),
    ContractCase("manual-association-update", ("G09", "G10"), manual_association_update),
    ContractCase("creative-kinds-batch", ("G01",), creative_kinds_and_batch),
    ContractCase("custom-targeting", ("G07",), custom_targeting_lookup),
    ContractCase("report-lifecycle", ("G11",), report_lifecycle),
    ContractCase("line-update-atomicity", ("G04",), line_update_atomicity),
    ContractCase("creative-updates", ("G08",), creative_updates),
    ContractCase("snapshot-create", ("G01", "H02", "H03"), create_and_snapshot),
    ContractCase("query-pages", ("G02",), filtered_pages),
    ContractCase("placeholder-readback", ("G03",), placeholder_readback),
    ContractCase("native-template-placeholder", ("G01", "G03"), native_template_placeholder),
    ContractCase("order-actions", ("G05",), order_action_counts),
    ContractCase("identity-fields", ("G06", "H02"), identity_fields),
    ContractCase("network-discovery", ("G06",), network_discovery),
    ContractCase("immediate-line-and-location-directory", ("G01", "G04"), immediate_line_and_location_directory),
    ContractCase("booking-clock-and-flight", ("G01", "G04", "G05"), booking_clock_and_flight),
    ContractCase("booked-daily-impressions", ("G01", "G04"), booked_daily_impressions),
    ContractCase("booked-standard-lines", ("G01", "G05"), booked_standard_lines),
    ContractCase("booked-display-line-defaults", ("G01", "G04", "G05"), booked_display_line_defaults),
    ContractCase("calculated-booking-fields", ("G01", "G04", "G05"), calculated_booking_fields),
    ContractCase("association-keys-actions", ("G09", "G10"), association_keys_and_actions),
    ContractCase("reserved-urls", ("S01",), seed_urls),
    ContractCase("none-goal", ("S02",), seed_none_goal),
    ContractCase("association-sizes", ("S03",), seed_association_sizes),
    ContractCase("clickthrough", ("S04",), seed_clickthrough),
    ContractCase("pause-resume", ("S05", "S06"), seed_pause_resume),
    ContractCase("priority-storage", ("G01", "G04"), priority_storage),
)


def execute_case(case: ContractCase, *, live: bool, destination: Path) -> None:
    """Both pytest legs use this exact case and preserve primary plus cleanup failures."""
    network = GamContract(live=live)
    primary: BaseException | None = None
    try:
        case.execute(network)
    except BaseException as failure:
        primary = failure
        raise
    finally:
        try:
            network.close(destination)
        except BaseException as cleanup:
            if primary is not None:
                raise BaseExceptionGroup("vendor case and owned cleanup both failed", [primary, cleanup]) from None
            raise
