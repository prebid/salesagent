"""Stand-ins for the GAM SOAP client, for tests that drive the GAM adapter.

Two stand-ins, one network:

* ``stub_gam_client`` stands in for ``googleads.ad_manager.AdManagerClient``, Google's
  client. Every way the adapter reaches a GAM service goes through it:
  ``GAMClientManager.get_service`` calls ``client.GetService``, the adapter and its
  targeting manager call ``client.GetService`` directly, and every construction of a client
  (the adapter's, a health check's, the approval and sync services') ends in
  ``ad_manager.AdManagerClient(...)``. ``GamSellerMixin`` (``tests/harness/gam.py``)
  patches the class on that module.
* ``stub_gam_client_manager`` stands in for this repo's ``GAMClientManager`` and serves the
  same client. It exists for tests that build the adapter from a config whose credentials
  could not be built (a key file path that does not exist), so the manager itself cannot
  run. ``build_gam_adapter`` builds the real adapter over one.

``serve_gam_report`` configures a ``stub_gam_client``'s ``ReportService`` to run one report
job, and returns the report body Google's report host serves (``gam_report_csv_dump``).

The adapter has no dry-run mode: every read and write it makes is a GAM call, so a test
that needs a line item states one.
"""

from __future__ import annotations

import csv
import gzip
import io
import itertools
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import requests
from googleads.errors import GoogleAdsServerFault
from zeep import xsd

from src.adapters import gam
from src.adapters.gam.utils.formatters import format_datetime_for_gam
from src.core.schemas import Principal
from src.core.security.egress.response import OutboundResult
from src.core.traffic_carrier import AdapterCreativeAsset, CreativeToTraffic, TagUrlRepresentation, TrafficSize
from tests.helpers.gam_credentials import encrypted_with_another_key


class SoapObject(dict):
    """A GAM (Zeep) object stand-in: production reads these by key AND by attribute."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


def _bound(statement: Mapping[str, Any]) -> dict[str, str]:
    """The bind variables of a PQL *statement* GAM was sent, by name, each value as text."""
    return {v["key"]: str(v["value"]["value"]) for v in statement.get("values") or []}


def _update_held(held: list[SoapObject], objects: list[Any], *, readonly: tuple[str, ...] = ()) -> list[SoapObject]:
    """GAM's ``update*``: each sent object replaces the one *held* under its ``id``, except its *readonly* fields.

    A *readonly* field keeps the value the network holds, or stays absent, whatever was sent.

    An id the network does not hold raises ``gam_fault``. Each answer is a copy.
    """
    by_id = {str(item["id"]): item for item in held}
    answered = []
    for obj in objects:
        item = by_id.get(str(obj["id"]))
        if item is None:
            raise gam_fault("CommonError.NOT_FOUND")
        kept = {key: item[key] for key in readonly if key in item}
        item.clear()
        item.update({key: value for key, value in obj.items() if key not in readonly}, **kept)
        answered.append(SoapObject(item))
    return answered


def gam_line_item(name: str, *, item_id: str = "1001", sizes: tuple[tuple[int, int], ...] = ((728, 90),)) -> SoapObject:
    """One line item in a GAM order, carrying the creative sizes it accepts."""
    return SoapObject(
        name=name,
        id=item_id,
        creativePlaceholders=[
            SoapObject(size=SoapObject(width=width, height=height), creativeSizeType="PIXEL") for width, height in sizes
        ],
    )


def gam_tag_asset(
    creative_id: str, *, line_item_id: str = "1001", package_id: str = "test_package", size: tuple[int, int] = (728, 90)
) -> AdapterCreativeAsset:
    """One creative as core hands ``add_creative_assets`` it: a display_tag tag URL fixed at *size*, on one line item."""
    width, height = size
    sizes = (TrafficSize(width=width, height=height),)
    carrier = CreativeToTraffic(
        creative_id=creative_id,
        format_kind="display_tag",
        representation=TagUrlRepresentation(url=f"https://ads.example.com/{creative_id}.js"),
        sizes=sizes,
        option_sizes=sizes,
        option_size_ranges=(),
    )
    return AdapterCreativeAsset(
        creative_id=creative_id,
        creative=carrier,
        name=f"Creative {creative_id}",
        package_assignments=[
            {"package_id": package_id, "weight": 100, "platform_line_item_id": line_item_id, "creative": carrier}
        ],
        platform_creative_id=None,
        platform_creative_outdated=False,
        click_url=None,
    )


def _custom_targeting_values(values: dict[tuple[int, str], int]) -> Callable[[dict[str, str]], SoapObject]:
    """``getCustomTargetingValuesByStatement`` answering the key id and name it is filtered on.

    Production looks a value up by ``customTargetingKeyId = <id> AND name = '<name>'`` and
    reads ``results[0].id``. An unknown pair answers no results.
    """

    def lookup(statement: dict[str, str]) -> SoapObject:
        query = statement["query"]
        key_id = int(query.split("customTargetingKeyId = ", 1)[1].split(" ", 1)[0])
        name = query.split("name = '", 1)[1].rstrip("'")
        found = [SoapObject(id=values[(key_id, name)])] if (key_id, name) in values else []
        return SoapObject(results=found)

    return lookup


def gam_criterion(key_id: int, value_ids: list[int], operator: str = "IS") -> dict[str, Any]:
    """One ``CustomCriteria`` as the targeting manager builds it for GAM."""
    return {"xsi_type": "CustomCriteria", "keyId": key_id, "operator": operator, "valueIds": value_ids}


def gam_criteria_set(operator: str, children: list[dict[str, Any]]) -> dict[str, Any]:
    """One ``CustomCriteriaSet`` (``"AND"`` or ``"OR"``) as the targeting manager builds it for GAM."""
    return {"xsi_type": "CustomCriteriaSet", "logicalOperator": operator, "children": children}


#: The ``create*`` methods the stand-in network answers as GAM does: with each sent object,
#: an id filled in. ``client.created_objects`` holds their answers, and nothing else.
GAM_CREATE_METHODS: frozenset[tuple[str, str]] = frozenset(
    {
        ("OrderService", "createOrders"),
        ("LineItemService", "createLineItems"),
        ("CreativeService", "createCreatives"),
        ("LineItemCreativeAssociationService", "createLineItemCreativeAssociations"),
    }
)


#: The stand-in network's time zone when a test states none. Neither UTC nor America/New_York,
#: so a test that does not state a zone cannot pass by matching a hard-coded label or an
#: unconverted UTC wall clock.
STAND_IN_NETWORK_TIME_ZONE = "America/Los_Angeles"

#: The GAM user the stand-in client signs in as when a test states none.
STAND_IN_CURRENT_USER_ID = "2000009"

#: The network the stand-in client answers as: its ``Network.networkCode``. The stand-in answers
#: to any network code a client is built with; this is the one it reports.
STAND_IN_NETWORK_CODE = "21700001"


def gam_fault(reason: str) -> GoogleAdsServerFault:
    """What googleads raises for a SOAP fault: GAM's ``[<reason> @ ]`` text, for an ``ApiError`` reason."""
    return GoogleAdsServerFault(None, message=f"[{reason} @ ]")


def calls_to(client: MagicMock, service: str, method: str) -> list[tuple[Any, ...]]:
    """Every call made to the stand-in *client*'s ``service.method``, in order, as ``call.args``."""
    return [call.args for call in getattr(client.GetService(service), method).call_args_list]


def _refusing(reason: str | None, times: int | None, answer: object) -> object:
    """A stand-in method's ``side_effect``: *answer*, after refusing with *reason* every time or *times* times."""
    if reason is None:
        return lambda *_args, **_kwargs: answer
    if times is None:
        return gam_fault(reason)
    return itertools.chain([gam_fault(reason)] * times, itertools.repeat(answer))


def stub_gam_client(
    *,
    line_items: tuple[SoapObject, ...] | list[SoapObject] = (),
    network_time_zone: str = STAND_IN_NETWORK_TIME_ZONE,
    network_fault: str | None = None,
    current_user_id: str = STAND_IN_CURRENT_USER_ID,
    current_user_fault: str | None = None,
    current_user_refusals: int | None = None,
    ad_units_fault: str | None = None,
    custom_targeting_values: dict[tuple[int, str], int] | None = None,
    all_networks: tuple[SoapObject, ...] = (),
    companies: tuple[SoapObject, ...] = (),
) -> MagicMock:
    """An ``AdManagerClient`` stand-in: one recorded GAM network.

    ``GetService(name)`` returns the same stand-in for a name for the life of the client,
    so a call on a service nobody configured is still recorded on it and readable
    afterwards. Configured answers:

    * ``CustomTargetingService.getCustomTargetingValuesByStatement`` answers from
      ``custom_targeting_values``, which maps ``(key_id, value_name)`` to the id GAM holds
      for that value, for the targeting paths that resolve value names. The stand-in does
      not create values: a name it does not hold fails the create call instead of being
      given an id, so a test states every value its targeting resolves.

    * ``NetworkService.getCurrentNetwork`` answers a network whose ``timeZone`` is
      ``network_time_zone``, with the ``id``, ``displayName`` and ``networkCode``
      (:data:`STAND_IN_NETWORK_CODE`) a connection test reports. Any other network field raises
      ``AttributeError``, so a new reader of the network record fails loudly instead of reading
      a ``MagicMock``. Given
      ``network_fault``, an ``ApiError`` reason such as ``"QuotaError.EXCEEDED_QUOTA"``, it
      refuses instead, raising ``gam_fault``.
    * ``NetworkService.getAllNetworks`` answers ``all_networks``, the networks an OAuth
      user's token reaches.
    * ``UserService.getCurrentUser`` answers a Zeep value (item/attribute access, no ``.get``),
      whose ``id`` is ``current_user_id``, with a ``name`` and an ``email``. Given ``current_user_fault``, an ``ApiError`` reason, it refuses
      instead, raising ``gam_fault``: every time, or the first ``current_user_refusals`` times and
      then answers.
    * ``CompanyService.getCompaniesByStatement`` answers ``companies``, all of them on one page
      (``totalResultSetSize`` is their number). Ceiling: it evaluates no PQL, so a type or name
      filter is not applied.
    * ``InventoryService.getAdUnitsByStatement``, given ``ad_units_fault``, an ``ApiError`` reason,
      refuses with ``gam_fault``. Without it the service is an unconfigured stand-in.
    * ``LineItemService.getLineItemsByStatement`` answers the line items the network holds,
      read at call time: ``client.line_items`` (seeded from ``line_items``; a test adds held
      line items there), then the line items it created. Each answer is a copy, as a real
      network's is: a caller that edits it changes nothing the network holds.
    * ``LineItemService.updateLineItems`` replaces each sent line item's fields on the one it holds by ``id``
      (an id it does not hold raises ``gam_fault``), except ``status``:
      ``LineItemSummary.status`` is "readonly" (Ad Manager API v202608).
    * ``OrderService.performOrderAction``, for an approval action (``ApproveOrders``,
      ``ApproveAndOverbookOrders``), sets ``status`` APPROVED on the order it created whose ``id``
      the statement binds (``orderId``) and answers ``numChanges: 1``. An order it already holds
      as APPROVED, or does not hold, is not changed: ``numChanges: 0``. Each reason in
      ``client.order_approval_faults`` refuses one approval, in order: a reason with ``gam_fault``,
      an exception (a transport failure) by raising it. The next
      ``client.order_approvals_unchanged`` approvals change nothing and answer ``numChanges: 0``,
      the order keeping its status. The next ``client.order_approval_replies_lost`` approvals
      approve the order and then raise ``requests``' ``ReadTimeout``: the reply never arrives.
      Any other action answers ``numChanges: 1``.
    * ``OrderService.getOrdersByStatement`` answers the created order the statement binds
      (``orderId``), with its ``status``: DRAFT until an approval changed it.
    * The ``create*`` methods in ``GAM_CREATE_METHODS`` answer each sent object with a copy
      carrying a fresh NUMERIC id, and keep that answer in ``client.created_objects``, keyed
      by ``(service, method)``: what the network holds after the scenario. The ids are
      numeric because production reads them back and converts: ``create_order`` does
      ``str(created[0]["id"])`` and the approval path then does ``int(order_id)``. The sent
      objects are not mutated. GAM keys a line item creative association by its line item
      and creative and gives it no id; the id this stand-in adds to one is its own, and
      nothing should read it. The next orders take the ids in ``client.next_order_ids``, in
      order, when a test states them. A line item in ``client.refused_line_items`` (line item id ->
      ``ApiError`` reason; a test adds them) refuses its association with ``gam_fault``.
    * ``CreativeService.updateCreatives`` replaces each sent creative in
      ``client.created_objects``, by the ``id`` GAM requires on an update, and answers it. An id
      the network does not hold raises ``gam_fault``. Given a reason in
      ``client.creative_update_fault`` it refuses instead, with ``gam_fault``. Each update stamps
      the creative's ``lastModifiedDateTime`` (``Creative.lastModifiedDateTime``), one second
      later than the update before it, so two updates
      never read back the same stamp. Ceiling: nobody has tried this call against real GAM; the
      stand-in does not model which fields GAM lets an update change (``Creative.size`` is
      read-only after creation), and it stamps no creative at creation.
    * ``LineItemCreativeAssociationService.performLineItemCreativeAssociationAction`` sets
      ``status`` (ACTIVE for ActivateLineItemCreativeAssociations, INACTIVE for
      DeactivateLineItemCreativeAssociations) on the associations it created for the statement's
      ``creativeId``; an association it has not acted on carries no status, which GAM reads as
      ACTIVE at creation. Ceiling: it reads the one bind variable and no other PQL.
    * ``LineItemCreativeAssociationService.getLineItemCreativeAssociationsByStatement``
      answers the associations the network created, read at call time.

    Ceilings:

    * ``getLineItemsByStatement`` and ``getLineItemCreativeAssociationsByStatement`` answer
      every line item and every association the network holds; they do not evaluate PQL.
    * A refused in-request approval starts the host's background approval thread
      (``order_approval_service.approve_on_booking``), which polls for minutes and can
      construct a client after the test has released the patch. The ``numChanges: 1`` answer keeps the approval on its success
      branch. A test that states a refusal joins the thread before it ends
      (``GamSellerMixin.refuse_first_gam_order_approvals``).
    """
    ids = itertools.count(9000001)
    created: dict[tuple[str, str], list[SoapObject]] = {}
    current_user = xsd.ComplexType(
        xsd.Sequence(
            [xsd.Element("id", xsd.Long()), xsd.Element("name", xsd.String()), xsd.Element("email", xsd.String())]
        )
    )(id=int(current_user_id), name="Stand-in trafficker", email="trafficker@stand-in.example")
    client = MagicMock()
    client.line_items = list(line_items)
    client.refused_line_items = {}
    client.creative_update_fault = None
    client.order_approval_faults = []
    client.order_approvals_unchanged = 0
    client.order_approval_replies_lost = 0
    client.next_order_ids = []

    def _creates(service: str, method: str) -> Callable[..., list[SoapObject]]:
        def _next_id() -> int:
            if service == "OrderService" and client.next_order_ids:
                return int(client.next_order_ids.pop(0))
            return next(ids)

        def _answer(objects: list[Any], *_args: Any, **_kwargs: Any) -> list[SoapObject]:
            answered = [SoapObject(obj, id=_next_id()) for obj in objects]
            created.setdefault((service, method), []).extend(answered)
            return answered

        return _answer

    def _held_line_items() -> list[SoapObject]:
        return [*client.line_items, *created.get(("LineItemService", "createLineItems"), [])]

    def _update_line_items(objects: list[Any], *_args: Any, **_kwargs: Any) -> list[SoapObject]:
        return _update_held(_held_line_items(), objects, readonly=("status",))

    def _created_order(statement: Mapping[str, Any]) -> SoapObject | None:
        """The order the network created whose ``id`` the *statement* binds (``orderId``), or None."""
        order_id = _bound(statement).get("orderId")
        return next((o for o in created.get(("OrderService", "createOrders"), []) if str(o["id"]) == order_id), None)

    def _order_action(action: Mapping[str, Any], statement: Mapping[str, Any], *_a: Any, **_k: Any) -> SoapObject:
        if action["xsi_type"] not in ("ApproveOrders", "ApproveAndOverbookOrders"):
            return SoapObject(numChanges=1)
        if client.order_approval_faults:
            fault = client.order_approval_faults.pop(0)
            raise fault if isinstance(fault, BaseException) else gam_fault(fault)
        order = _created_order(statement)
        if client.order_approvals_unchanged:
            client.order_approvals_unchanged -= 1
            return SoapObject(numChanges=0)
        if order is None or order.get("status") == "APPROVED":
            return SoapObject(numChanges=0)
        order["status"] = "APPROVED"
        if client.order_approval_replies_lost:
            client.order_approval_replies_lost -= 1
            raise requests.exceptions.ReadTimeout("read timed out")
        return SoapObject(numChanges=1)

    def _orders_by_statement(statement: Mapping[str, Any], *_a: Any, **_k: Any) -> SoapObject:
        order = _created_order(statement)
        held = [] if order is None else [SoapObject(order, status=order.get("status", "DRAFT"))]
        return SoapObject(results=held, totalResultSetSize=len(held))

    def _read_back(line_item: SoapObject) -> SoapObject:
        """A created line item as GAM answers for it: its placeholders in another order than written.

        One observed sample, not a known GAM sort rule: R9's e2e run 025d613f wrote a line item's
        placeholders [300x600, 728x90] and read its association back [728x90, 300x600]. Reversed
        here, so nothing graded may depend on which order comes back.
        """
        placeholders = line_item.get("creativePlaceholders")
        if not placeholders:
            return SoapObject(line_item)
        return SoapObject(line_item, creativePlaceholders=list(reversed(placeholders)))

    services: dict[str, MagicMock] = {
        "LineItemService": MagicMock(
            getLineItemsByStatement=MagicMock(
                side_effect=lambda *_args: SoapObject(
                    results=[
                        *(SoapObject(item) for item in client.line_items),
                        *(_read_back(item) for item in created.get(("LineItemService", "createLineItems"), [])),
                    ]
                )
            ),
            updateLineItems=MagicMock(side_effect=_update_line_items),
        ),
        "OrderService": MagicMock(
            performOrderAction=MagicMock(side_effect=_order_action),
            getOrdersByStatement=MagicMock(side_effect=_orders_by_statement),
        ),
        "NetworkService": MagicMock(
            getCurrentNetwork=MagicMock(
                return_value=SoapObject(
                    id=4217,
                    displayName="Stand-in network",
                    networkCode=STAND_IN_NETWORK_CODE,
                    timeZone=network_time_zone,
                ),
                side_effect=None if network_fault is None else gam_fault(network_fault),
            ),
            getAllNetworks=MagicMock(return_value=list(all_networks)),
        ),
        "UserService": MagicMock(
            getCurrentUser=MagicMock(side_effect=_refusing(current_user_fault, current_user_refusals, current_user))
        ),
        "CompanyService": MagicMock(
            getCompaniesByStatement=MagicMock(
                side_effect=lambda *_args: SoapObject(results=list(companies), totalResultSetSize=len(companies))
            )
        ),
        "CustomTargetingService": MagicMock(
            getCustomTargetingValuesByStatement=MagicMock(
                side_effect=_custom_targeting_values(custom_targeting_values or {})
            ),
            createCustomTargetingValues=MagicMock(
                side_effect=RuntimeError("the GAM stand-in creates no custom targeting values")
            ),
        ),
    }
    for service, method in GAM_CREATE_METHODS:
        setattr(services.setdefault(service, MagicMock()), method, MagicMock(side_effect=_creates(service, method)))

    updates = itertools.count(1)
    first_update = datetime.now(UTC)

    def _update_creatives(objects: list[Any], *_args: Any, **_kwargs: Any) -> list[SoapObject]:
        if client.creative_update_fault is not None:
            raise gam_fault(client.creative_update_fault)
        stamp = format_datetime_for_gam(first_update + timedelta(seconds=next(updates)), network_time_zone)
        return _update_held(
            created.setdefault(("CreativeService", "createCreatives"), []),
            [{**obj, "lastModifiedDateTime": stamp} for obj in objects],
        )

    services["CreativeService"].updateCreatives = MagicMock(side_effect=_update_creatives)
    lica = "LineItemCreativeAssociationService"
    _associate = _creates(lica, "createLineItemCreativeAssociations")

    def _associate_unless_refused(objects: list[Any], *args: Any, **kwargs: Any) -> list[SoapObject]:
        for obj in objects:
            reason = client.refused_line_items.get(str(obj["lineItemId"]))
            if reason is not None:
                raise gam_fault(reason)
        return _associate(objects, *args, **kwargs)

    services[lica].createLineItemCreativeAssociations = MagicMock(side_effect=_associate_unless_refused)

    _serving = {"ActivateLineItemCreativeAssociations": "ACTIVE", "DeactivateLineItemCreativeAssociations": "INACTIVE"}

    def _association_action(action: Mapping[str, Any], statement: Mapping[str, Any], *_a: Any, **_k: Any) -> SoapObject:
        creative_id = _bound(statement)["creativeId"]
        held = [
            a
            for a in created.get((lica, "createLineItemCreativeAssociations"), [])
            if str(a["creativeId"]) == creative_id
        ]
        for association in held:
            association["status"] = _serving[action["xsi_type"]]
        return SoapObject(numChanges=len(held))

    services[lica].performLineItemCreativeAssociationAction = MagicMock(side_effect=_association_action)
    services[lica].getLineItemCreativeAssociationsByStatement = MagicMock(
        side_effect=lambda *_args: SoapObject(
            results=list(created.get((lica, "createLineItemCreativeAssociations"), []))
        )
    )

    if ad_units_fault is not None:
        services["InventoryService"] = MagicMock(getAdUnitsByStatement=MagicMock(side_effect=gam_fault(ad_units_fault)))

    client.GetService.side_effect = lambda name, *_args, **_kwargs: services.setdefault(name, MagicMock())
    client.created_objects = created
    # Each service by name, so a reader can see the calls on one without asking for it again.
    client.services = services
    return client


def stub_gam_client_manager(
    *,
    line_items: tuple[SoapObject, ...] | list[SoapObject] = (),
    custom_targeting_values: dict[tuple[int, str], int] | None = None,
) -> MagicMock:
    """A ``GAMClientManager`` instance stand-in serving one ``stub_gam_client`` network.

    ``get_client()`` returns the client and ``get_service(name)`` resolves through its
    ``GetService``, so both of the adapter's access paths reach the same per-service
    stand-ins. ``get_statement_builder()`` is Google's own ``StatementBuilder``, so the
    stand-ins receive the PQL statement production sends.
    """
    from googleads import ad_manager

    client = stub_gam_client(line_items=line_items, custom_targeting_values=custom_targeting_values)
    client_manager = MagicMock()
    client_manager.get_client.return_value = client
    client_manager.get_service.side_effect = client.GetService
    client_manager.get_statement_builder.side_effect = ad_manager.StatementBuilder
    return client_manager


#: Where the stand-in ``ReportService`` says a finished report can be downloaded: a host
#: ``ReportingConfig.ALLOWED_DOMAINS`` accepts, so the seller's provenance check runs for real.
GAM_REPORT_DOWNLOAD_URL = "https://storage.googleapis.com/gam-reports/report.csv.gz"

#: The download of a finished GAM report from Google's report host, by the name
#: ``src.adapters.gam.reporting_service`` calls it: the egress seam's entry point. The patch target for a
#: test that serves the report body without an origin.
GAM_REPORT_DOWNLOAD_TARGET = "src.adapters.gam.reporting_service.send"


def gam_report_csv_dump(rows: Sequence[Mapping[str, object]]) -> bytes:
    """The gzipped ``CSV_DUMP`` body GAM serves for a finished report holding *rows*.

    Rows are keyed by GAM's own column names (``Dimension.*``, ``Column.*``) and written
    verbatim under a header taken from the first row. No column has a default: a caller
    states exactly the columns it means. No rows is a header-less, empty report.
    """
    text = io.StringIO()
    if rows:
        writer = csv.DictWriter(text, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return gzip.compress(text.getvalue().encode())


def gam_delivery_row(
    *,
    advertiser_id: str,
    order_id: str,
    line_item_id: str,
    impressions: int,
    spend: float,
    date: str = "2025-01-15",
) -> dict[str, object]:
    """One row of a GAM delivery report, keyed by GAM's own column names.

    *spend* is in currency; GAM reports revenue in micros, so the row carries it that way.
    """
    return {
        "Dimension.DATE": date,
        "Dimension.ADVERTISER_ID": advertiser_id,
        "Dimension.ORDER_ID": order_id,
        "Dimension.LINE_ITEM_ID": line_item_id,
        "Column.AD_SERVER_IMPRESSIONS": impressions,
        "Column.AD_SERVER_CLICKS": 0,
        "Column.AD_SERVER_CPM_AND_CPC_REVENUE": round(spend * 1_000_000),
    }


def serve_gam_report(
    client: MagicMock,
    *,
    rows: Sequence[Mapping[str, object]] = (),
    job_status: str = "COMPLETED",
    download_url: str = GAM_REPORT_DOWNLOAD_URL,
) -> OutboundResult:
    """Make *client*'s ``ReportService`` run a report job that ends in *job_status*.

    ``runReportJob`` answers a job with an id, ``getReportJobStatus`` answers
    *job_status*, and ``getReportDownloadURL`` answers *download_url*. Returns what Google's
    report host serves for that URL: the gzipped ``CSV_DUMP`` of *rows* as the egress seam
    returns it. Patch the seller's download with it; a caller serving the body from its own
    origin passes ``download_url`` and ignores the return value.

    Ceiling: the stand-in does not evaluate the report query. It answers the configured rows
    whatever dimensions, dates and filter the seller sent.
    """
    report_service = client.GetService("ReportService")
    report_service.runReportJob.return_value = SoapObject(id=8000001)
    report_service.getReportJobStatus.return_value = job_status
    report_service.getReportDownloadURL.return_value = download_url
    return OutboundResult(
        http_status=200, headers={}, content=gam_report_csv_dump(rows), attempts=1, duration_seconds=0.0
    )


def build_gam_adapter(
    client_manager: MagicMock,
    *,
    principal: Principal | None = None,
    settings: gam.Settings | None = None,
    tenant_id: str = "test_tenant",
) -> gam.Adapter:
    """The real GAM adapter, built over ``client_manager`` in place of the GAM client.

    By default the principal is mapped to GAM advertiser 123 and the settings name network
    123456 and trafficker ``trafficker_123``; a test passes only what it needs to differ.
    The advertiser is the principal's ``google_ad_manager`` mapping, as production reads it,
    and the identity is the one ``PrincipalFactory`` builds for that principal.
    """
    from src.adapters.gam.settings import OAuth
    from tests.factories.principal import PrincipalFactory

    principal = principal or Principal(
        principal_id="test_principal",
        name="Test Principal",
        platform_mappings={"google_ad_manager": {"advertiser_id": "123"}},
    )
    settings = settings or gam.Settings(
        network_code="123456",
        trafficker_id="trafficker_123",
        # Never decrypted: the client manager stands in for the one that would sign in with it,
        # so the token is ciphertext under a key of its own and needs no ENCRYPTION_KEY.
        auth=OAuth(refresh_token=encrypted_with_another_key("stand-in")),
    )
    identity = PrincipalFactory.make_identity(
        principal_id=principal.principal_id,
        tenant_id=tenant_id,
        platform_mappings=dict(principal.platform_mappings),
    )
    with patch("src.adapters.gam.adapter.GAMClientManager", return_value=client_manager):
        return gam.Adapter(settings, identity)
