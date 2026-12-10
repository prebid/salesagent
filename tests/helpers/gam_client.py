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
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

from googleads import ad_manager
from googleads.errors import GoogleAdsServerFault
from zeep import xsd
from zeep.helpers import serialize_object

from src.adapters.gam.utils.formatters import format_datetime_for_gam
from src.adapters.google_ad_manager import GoogleAdManager
from src.core.schemas import Principal
from src.core.security.egress.response import OutboundResult
from src.core.traffic_carrier import CreativeToTraffic, TagUrlRepresentation, TrafficSize


class SoapObject(dict):
    """A GAM (Zeep) object stand-in: production reads these by key AND by attribute."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


# The status each line item action leaves a line item in (LineItemService.performLineItemAction).
_LINE_ITEM_ACTION_STATUS = {"PauseLineItems": "PAUSED", "ResumeLineItems": "READY"}


def _bound(statement: Mapping[str, Any]) -> dict[str, str]:
    """The bind variables of a PQL *statement* GAM was sent, by name, each value as text."""
    columns = {
        parameter: field
        for field, parameter in re.findall(r"(\w+)\s*(?:=|LIKE)\s*:(\w+)", statement.get("query", ""), re.IGNORECASE)
    }
    return {columns.get(v["key"], v["key"]): str(v["value"]["value"]) for v in statement.get("values") or []}


def _update_held(
    held: list[SoapObject], objects: list[Any], *, readonly: tuple[str, ...] = (), identity: tuple[str, ...] = ("id",)
) -> list[SoapObject]:
    """GAM's ``update*``: each sent object replaces the one *held* under its ``id``, except its *readonly* fields.

    A *readonly* field keeps the value the network holds, or stays absent, whatever was sent.

    An id the network does not hold raises ``gam_fault``. Each answer is a copy.
    """
    by_id = {tuple(str(item[field]) for field in identity): item for item in held}
    answered = []
    for obj in objects:
        item = by_id.get(tuple(str(obj[field]) for field in identity))
        if item is None:
            raise gam_fault("CommonError.NOT_FOUND")
        kept = {key: item[key] for key in readonly if key in item}
        item.clear()
        item.update({key: value for key, value in obj.items() if key not in readonly}, **kept)
        answered.append(SoapObject(item))
    return answered


def gam_image_creative(name: str, advertiser_id: str | int, image_url: str) -> dict[str, Any]:
    """The image redirect creative held by the real or in-process GAM network."""
    return {
        "xsi_type": "ImageRedirectCreative",
        "name": name,
        "advertiserId": advertiser_id,
        "size": {"width": 300, "height": 250, "isAspectRatio": False},
        "imageUrl": image_url,
        "destinationUrl": image_url,
    }


def gam_line_item(name: str, *, item_id: str = "1001", sizes: tuple[tuple[int, int], ...] = ((728, 90),)) -> SoapObject:
    """One line item in a GAM order, carrying the creative sizes it accepts."""
    return SoapObject(
        name=name,
        id=item_id,
        creativePlaceholders=[
            SoapObject(size=SoapObject(width=width, height=height), creativeSizeType="PIXEL") for width, height in sizes
        ],
    )


def gam_tag_asset(creative_id: str, *, size: tuple[int, int] = (728, 90)) -> CreativeToTraffic:
    """A fixed-size display-tag creative for the native GAM planner."""
    width, height = size
    sizes = (TrafficSize(width=width, height=height),)
    return CreativeToTraffic(
        creative_id=creative_id,
        format_kind="display_tag",
        representation=TagUrlRepresentation(url=f"https://ads.example.com/{creative_id}.js"),
        sizes=sizes,
        option_sizes=sizes,
        option_size_ranges=(),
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
STAND_IN_NETWORK_CURRENCY = "USD"

#: The GAM user the stand-in client signs in as when a test states none.
STAND_IN_CURRENT_USER_ID = "2000009"


def gam_fault(reason: str) -> GoogleAdsServerFault:
    """What googleads raises for a SOAP fault: GAM's ``[<reason> @ ]`` text, for an ``ApiError`` reason."""
    return GoogleAdsServerFault(None, message=f"[{reason} @ ]")


def stub_gam_client(
    *,
    line_items: tuple[SoapObject, ...] | list[SoapObject] = (),
    network_time_zone: str = STAND_IN_NETWORK_TIME_ZONE,
    network_fault: str | None = None,
    primary_currency: str = STAND_IN_NETWORK_CURRENCY,
    secondary_currencies: Sequence[str] = (),
    current_user_id: str = STAND_IN_CURRENT_USER_ID,
    current_user_fault: str | None = None,
    custom_targeting_values: dict[tuple[int, str], int] | None = None,
    all_networks: tuple[SoapObject, ...] = (),
    order_approval_faults: Sequence[str] = (),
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
      ``network_time_zone``. Any other network field raises ``AttributeError``, so a new
      reader of the network record fails loudly instead of reading a ``MagicMock``. Given
      ``network_fault``, an ``ApiError`` reason such as ``"QuotaError.EXCEEDED_QUOTA"``, it
      refuses instead, raising ``gam_fault``.
    * ``NetworkService.getAllNetworks`` answers ``all_networks``, the networks an OAuth
      user's token reaches.
    * ``UserService.getCurrentUser`` answers a Zeep value (item/attribute access, no ``.get``),
      whose ``id`` is ``current_user_id``. Given ``current_user_fault``, an ``ApiError`` reason, it refuses
      instead, raising ``gam_fault``.
    * ``LineItemService.getLineItemsByStatement`` answers the line items the network holds,
      read at call time: ``client.line_items`` (seeded from ``line_items``; a test adds held
      line items there), then the line items it created. Each answer is a copy, as a real
      network's is: a caller that edits it changes nothing the network holds.
    * ``LineItemService.updateLineItems`` replaces each sent line item's fields on the one it holds by ``id``
      (an id it does not hold raises ``gam_fault``), except ``status``:
      ``LineItemSummary.status`` is "readonly" (Ad Manager API v202608).
    * ``LineItemService.performLineItemAction`` is the way a line item's ``status`` changes:
      ``PauseLineItems`` sets PAUSED and ``ResumeLineItems`` sets READY on the held line item
      whose ``id`` the statement binds (``lineItemId``), and it answers ``numChanges``, the
      count it changed (0 for a line item already in that status, or one it does not hold).
      On a line item the network created in an order no approval action has approved, it
      raises ``LineItemOperationError.NOT_APPLICABLE``, as GAM does for a draft order
      (observed 2026-12-03). A seeded line item names no order and takes the action.
      Ceiling: it reads only ``lineItemId``, knows only these two actions (another raises
      ``KeyError``), and does not model the other refusals a real network makes, such as
      ``ResumeLineItems`` on a line item with no active creative. A scenario can state a
      refusal in ``client.line_item_action_faults``, keyed by (action type, line item id);
      the external SOAP call then raises that reason through ``gam_fault``.
    * ``OrderService.performOrderAction`` answers ``numChanges: 1``, so the adapter's
      in-request approval takes its success branch (``approve_order``). An approval action
      (``ApproveOrders``, ``ApproveAndOverbookOrders``) sets ``status`` APPROVED on the order it
      created whose ``id`` the statement binds (``orderId``). ``order_approval_faults``
      are the consecutive approval refusals before that network becomes ready.
    * The ``create*`` methods in ``GAM_CREATE_METHODS`` answer each sent object with a copy
      carrying a fresh NUMERIC id, and keep that answer in ``client.created_objects``, keyed
      by ``(service, method)``: what the network holds after the scenario. The ids are
      numeric because production reads them back and converts: ``create_order`` does
      ``str(created[0]["id"])`` and the approval path then does ``int(order_id)``. The sent
      objects are not mutated. GAM keys a line item creative association by its line item
      and creative and gives it no id; the id this stand-in adds to one is its own, and
      nothing should read it. A line item in ``client.refused_line_items`` (line item id ->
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
    * A test must not drive the adapter's background approval path
      (``google_ad_manager.py`` starts it when the in-request approval fails): its daemon
      thread polls for minutes and can construct a client after the test has released the
      patch. The ``numChanges: 1`` answer keeps the in-request approval on its success
      branch, so the thread is not started.
    """
    ids = itertools.count(9000001)
    created: dict[tuple[str, str], list[SoapObject]] = {}
    client = MagicMock()
    client.line_items = list(line_items)
    client.orders = []
    client.creatives = []
    client.refused_line_items = {}
    client.line_item_action_faults = {}
    client.creative_update_fault = None
    client.creative_update_fault_after_write = None

    def _creates(service: str, method: str) -> Callable[..., list[SoapObject]]:
        def _answer(objects: list[Any], *_args: Any, **_kwargs: Any) -> list[SoapObject]:
            answered = [SoapObject(obj, id=next(ids)) for obj in objects]
            for row in answered:
                if method == "createOrders":
                    row.update(status="DRAFT", isArchived=False)
                elif method == "createLineItemCreativeAssociations":
                    row.update(status="ACTIVE")
                elif method == "createLineItems":
                    row.update(status="DRAFT", isArchived=False)
                    if row.get("startDateTimeType") == "IMMEDIATELY":
                        row["startDateTime"] = format_datetime_for_gam(datetime.now(UTC), network_time_zone)
            created.setdefault((service, method), []).extend(answered)
            return answered

        return _answer

    def _held_orders() -> list[SoapObject]:
        return [*client.orders, *created.get(("OrderService", "createOrders"), [])]

    def _held_line_items() -> list[SoapObject]:
        return [*client.line_items, *created.get(("LineItemService", "createLineItems"), [])]

    def _update_line_items(objects: list[Any], *_args: Any, **_kwargs: Any) -> list[SoapObject]:
        return _update_held(_held_line_items(), objects, readonly=("status",))

    def _in_an_unapproved_order(line_item: SoapObject) -> bool:
        orders = _held_orders()
        return "orderId" in line_item and not any(
            str(order["id"]) == str(line_item["orderId"]) and order.get("status") == "APPROVED" for order in orders
        )

    def _matches_bound(row: SoapObject, key: str, value: str, statement: Mapping[str, Any]) -> bool:
        held = row.get(key, row.get("id") if key == "lineItemId" else None)
        if key == "name" and re.search(r"\bname\s+LIKE\s+:", statement.get("query", ""), re.IGNORECASE):
            pattern = re.escape(value).replace("%", ".*").replace("_", ".")
            return isinstance(held, str) and re.fullmatch(pattern, held) is not None
        return str(held) == value

    def _scoped(rows: Sequence[SoapObject], statement: Mapping[str, Any]) -> list[SoapObject]:
        bindings = _bound(statement)
        return [
            row for row in rows if all(_matches_bound(row, key, value, statement) for key, value in bindings.items())
        ]

    def _page(rows: Sequence[SoapObject], statement: Mapping[str, Any]) -> SoapObject:
        matched = _scoped(rows, statement)
        return SoapObject(totalResultSetSize=len(matched), results=[SoapObject(row) for row in matched])

    def _line_item_action(action: Mapping[str, Any], statement: Mapping[str, Any], *_a: Any, **_k: Any) -> SoapObject:
        action_name = action["xsi_type"]
        bindings = _bound(statement)
        line_item_id = bindings.get("id", bindings.get("lineItemId"))
        fault = client.line_item_action_faults.get((action_name, line_item_id))
        if fault is not None:
            raise gam_fault(fault)
        named = _scoped(_held_line_items(), statement)
        if action_name in {"ArchiveLineItems", "UnarchiveLineItems"}:
            field, wanted = "isArchived", action_name == "ArchiveLineItems"
        else:
            field, wanted = "status", _LINE_ITEM_ACTION_STATUS[action_name]
            if any(_in_an_unapproved_order(item) for item in named):
                raise gam_fault("LineItemOperationError.NOT_APPLICABLE")
        changed = [item for item in named if item.get(field) != wanted]
        for item in changed:
            item[field] = wanted
        return SoapObject(numChanges=len(changed))

    approval_faults = iter(order_approval_faults)

    def _order_action(action: Mapping[str, Any], statement: Mapping[str, Any], *_a: Any, **_k: Any) -> SoapObject:
        action_name = action["xsi_type"]
        if action_name in ("ApproveOrders", "ApproveAndOverbookOrders"):
            if (fault := next(approval_faults, None)) is not None:
                raise gam_fault(fault)
            field, wanted = "status", "APPROVED"
        elif action_name == "DisapproveOrders":
            field, wanted = "status", "DISAPPROVED"
        elif action_name in {"ArchiveOrders", "UnarchiveOrders"}:
            field, wanted = "isArchived", action_name == "ArchiveOrders"
        else:
            raise ValueError(f"Unknown order action {action_name}")
        bound = _bound(statement)
        if "orderId" in bound:
            bound["id"] = bound.pop("orderId")
        changed = [
            row
            for row in _held_orders()
            if all(str(row.get(key)) == value for key, value in bound.items()) and row.get(field) != wanted
        ]
        for row in changed:
            row[field] = wanted
            if action_name == "DisapproveOrders":
                for item in _held_line_items():
                    if str(item.get("orderId")) == str(row["id"]):
                        item["status"] = "DISAPPROVED"
        return SoapObject(numChanges=len(changed))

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
                side_effect=lambda statement, *_args: _page([_read_back(row) for row in _held_line_items()], statement)
            ),
            updateLineItems=MagicMock(side_effect=_update_line_items),
            performLineItemAction=MagicMock(side_effect=_line_item_action),
        ),
        "OrderService": MagicMock(
            performOrderAction=MagicMock(side_effect=_order_action),
            getOrdersByStatement=MagicMock(side_effect=lambda statement, *_args: _page(_held_orders(), statement)),
        ),
        "NetworkService": MagicMock(
            getCurrentNetwork=MagicMock(
                return_value=SoapObject(
                    timeZone=network_time_zone,
                    currencyCode=primary_currency,
                    secondaryCurrencyCodes=list(secondary_currencies),
                ),
                side_effect=None if network_fault is None else gam_fault(network_fault),
            ),
            getAllNetworks=MagicMock(return_value=list(all_networks)),
        ),
        "UserService": MagicMock(
            getCurrentUser=MagicMock(
                return_value=xsd.ComplexType(
                    xsd.Sequence([xsd.Element("id", xsd.Long()), xsd.Element("name", xsd.String())])
                )(id=int(current_user_id), name="Stand-in trafficker"),
                side_effect=None if current_user_fault is None else gam_fault(current_user_fault),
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

    def _held_creatives() -> list[SoapObject]:
        return [*client.creatives, *created.get(("CreativeService", "createCreatives"), [])]

    def _update_creatives(objects: list[Any], *_args: Any, **_kwargs: Any) -> list[SoapObject]:
        if client.creative_update_fault is not None:
            raise gam_fault(client.creative_update_fault)
        stamp = format_datetime_for_gam(first_update + timedelta(seconds=next(updates)), network_time_zone)
        answered = _update_held(
            _held_creatives(),
            [{**obj, "lastModifiedDateTime": stamp} for obj in objects],
        )
        if client.creative_update_fault_after_write is not None:
            reason = client.creative_update_fault_after_write
            client.creative_update_fault_after_write = None
            raise gam_fault(reason)
        return answered

    def _read_creatives(statement: Mapping[str, Any], *_args: Any) -> SoapObject:
        page = _page(_held_creatives(), statement)
        # Each GetService call loads its own Zeep schema and materializes fresh Size objects.
        size_type = xsd.ComplexType(
            xsd.Sequence(
                [
                    xsd.Element("width", xsd.Int()),
                    xsd.Element("height", xsd.Int()),
                    xsd.Element("isAspectRatio", xsd.Boolean()),
                ]
            )
        )
        for row in page.results:
            if row.get("size") is not None:
                row["size"] = size_type(**({"isAspectRatio": False} | dict(serialize_object(row["size"]))))
        return page

    services["CreativeService"].getCreativesByStatement = MagicMock(side_effect=_read_creatives)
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
        held = _scoped(created.get((lica, "createLineItemCreativeAssociations"), []), statement)
        for association in held:
            association["status"] = _serving[action["xsi_type"]]
        return SoapObject(numChanges=len(held))

    services[lica].updateLineItemCreativeAssociations = MagicMock(
        side_effect=lambda objects, *_args: _update_held(
            created.get((lica, "createLineItemCreativeAssociations"), []),
            objects,
            readonly=("id", "status"),
            identity=("lineItemId", "creativeId"),
        )
    )
    services[lica].performLineItemCreativeAssociationAction = MagicMock(side_effect=_association_action)
    services[lica].getLineItemCreativeAssociationsByStatement = MagicMock(
        side_effect=lambda statement, *_args: _page(
            created.get((lica, "createLineItemCreativeAssociations"), []), statement
        )
    )

    client.GetService.side_effect = lambda name, *_args, **_kwargs: services.setdefault(name, MagicMock())
    client.created_objects = created
    return client


def stub_gam_client_manager(
    *,
    line_items: tuple[SoapObject, ...] | list[SoapObject] = (),
    custom_targeting_values: dict[tuple[int, str], int] | None = None,
) -> MagicMock:
    """A ``GAMClientManager`` instance stand-in serving one ``stub_gam_client`` network.

    ``get_client()`` returns the client and ``get_service(name)`` resolves through its
    ``GetService``, so both of the adapter's access paths reach the same per-service
    stand-ins.
    """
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
#: ``src.adapters.gam_reporting_service`` calls it: the egress seam's entry point. The patch target for a
#: test that serves the report body without an origin.
GAM_REPORT_DOWNLOAD_TARGET = "src.adapters.gam_reporting_service.send"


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
    config: dict[str, Any] | None = None,
    tenant_id: str = "test_tenant",
) -> GoogleAdManager:
    """The real GAM adapter, built over ``client_manager`` in place of the GAM client.

    By default the principal is mapped to GAM advertiser 123 and the config names network
    123456 and trafficker ``trafficker_123``; a test passes only what it needs to differ.
    The advertiser is the principal's ``google_ad_manager`` mapping, as production reads it.
    """
    principal = principal or Principal(
        principal_id="test_principal",
        name="Test Principal",
        platform_mappings={"google_ad_manager": {"advertiser_id": "123"}},
    )
    config = config or {
        "network_code": "123456",
        "service_account_key_file": "/path/to/key.json",
        "trafficker_id": "trafficker_123",
    }
    with patch("src.adapters.google_ad_manager.GAMClientManager", return_value=client_manager):
        return GoogleAdManager(
            config=config,
            principal=principal,
            network_code=config["network_code"],
            advertiser_id=principal.platform_mappings["google_ad_manager"]["advertiser_id"],
            trafficker_id=config["trafficker_id"],
            tenant_id=tenant_id,
            tenant_ai_config=None,
        )
