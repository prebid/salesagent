"""The configured Google Ad Manager suite network, as one e2e scenario uses it.

On e2e the live server builds production's ``GoogleAdManager`` from the tenant's
``adapter_config`` row, and the row names the network the environment configures
(``ToolingSettings.gam_suite_network``). What a GAM Then grades is then what that network
holds, read back through the GAM API here, by the scenario's own objects:

* **orders**: every order whose name starts with the scenario's prefix. The seller's naming
  templates lead every order and line item name with it (``onboard_gam(name_prefix=...)``),
  so an order the seller created and failed to record is read back too;
* **line items**: every line item of those orders;
* **creatives**: the ids the seller recorded on the tenant's creatives
  (``ad_server_creative_id``), read off the live server's database by the env;
* **associations**: every association on those line items.

Objects this harness put on the network for a Given (a booked order and its line items, a
creative GAM already holds) are the network's state before the scenario, not the seller's
work, so they are read as such and never reported as created. A creative template a Given
names is one the network already holds (:meth:`ConfiguredGamNetwork.hold_template`): the API
creates none.

The network names objects with its own ids, and a scenario names them with the ids it
wrote (an advertiser "3000001", a booked line item "9000001"). Each id the harness
realized for a scenario id is reported under the scenario's id, so one assertion grades
both realizations. An id the scenario did not name is reported as the network gave it.

GAM's answer is read as the stand-in records what was sent: an unset field (``None``, or an
empty list) is absent, and so is the ``isAspectRatio: false`` GAM may fill in on a size sent
without it.

Isolation and cleanup: the prefix is one per test process and scenario
(:data:`RUN_PREFIX`), and :meth:`ConfiguredGamNetwork.archive` archives the scenario's
orders and line items when the env exits. GAM has no creative archive; creatives stay.
"""

from __future__ import annotations

import copy
import logging
import re
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from src.core.config import GamSuiteNetwork
    from tests.helpers.gam_capture import CapturedOperation

logger = logging.getLogger(__name__)

#: The declaration of every GAM test in an environment with no GAM setting at all
#: (``ToolingSettings.gam_suite_network`` is ``None``): an e2e scenario's E2EUnsupportedSetup
#: reason, a requires_gam test's xfail reason.
NO_GAM_NETWORK = "this environment configures no GAM network"


def configured_network() -> GamSuiteNetwork:
    """The GAM network the environment configures, for an e2e Given that needs it.

    No GAM setting at all is :data:`NO_GAM_NETWORK`, declared as an E2EUnsupportedSetup. A
    partial configuration raises ``GamSuiteNetworkUnconfigured``, naming each unset setting.
    """
    from src.core.config import ToolingSettings
    from tests.harness._realize import E2EUnsupportedSetup

    network = ToolingSettings().gam_suite_network()
    if network is None:
        raise E2EUnsupportedSetup(NO_GAM_NETWORK)
    return network


#: This test process's part of every name it gives a GAM object.
RUN_PREFIX = f"sa-e2e-{uuid.uuid4().hex[:8]}"

#: The keys of a GAM object that hold another object's id.
_ID_KEYS = frozenset(
    {"id", "advertiserId", "traffickerId", "adUnitId", "orderId", "lineItemId", "creativeId", "creativeTemplateId"}
)

#: Where each create method of the seller's is read back, and the statement's subject.
_READ_BACK = {
    ("OrderService", "createOrders"): "orders",
    ("LineItemService", "createLineItems"): "line_items",
    ("CreativeService", "createCreatives"): "creatives",
    ("LineItemCreativeAssociationService", "createLineItemCreativeAssociations"): "associations",
}


def _plain(value: Any) -> Any:
    """GAM's answer as plain data: a SOAP object is a dict of its set fields, a size has no default aspect flag."""
    if isinstance(value, list):
        return [_plain(item) for item in value]
    values = getattr(value, "__values__", None)
    if values is None:
        return value
    fields = {key: _plain(item) for key, item in values.items() if item is not None and item != []}
    if set(fields) <= {"width", "height", "isAspectRatio"} and fields.get("isAspectRatio") is False:
        del fields["isAspectRatio"]
    return fields


def scenario_named(objects: Sequence[Any], scenario_ids: Mapping[str, str | int]) -> list[dict[str, Any]]:
    """GAM's *objects* as plain data, each carrying its ``xsi_type``, with every id in *scenario_ids* under the scenario's id."""

    def renamed(value: Any) -> Any:
        if isinstance(value, list):
            return [renamed(item) for item in value]
        if not isinstance(value, dict):
            return value
        return {
            key: scenario_ids.get(str(item), item) if key in _ID_KEYS else renamed(item) for key, item in value.items()
        }

    return [{**renamed(_plain(obj)), "xsi_type": obj._xsd_type.name} for obj in objects]


def line_item_payload(
    *,
    name: str,
    order_id: str | int,
    ad_unit_id: str,
    currency: str,
    time_zone: str,
    end: datetime,
    width: int = 300,
    height: int = 250,
) -> dict[str, object]:
    """The valid booked line-item control, shared by setup and paired vendor cases."""
    return {
        "name": name,
        "orderId": order_id,
        "targeting": {
            "inventoryTargeting": {"targetedAdUnits": [{"adUnitId": ad_unit_id, "includeDescendants": True}]}
        },
        "creativePlaceholders": [{"size": {"width": width, "height": height, "isAspectRatio": False}}],
        "lineItemType": "PRICE_PRIORITY",
        "priority": 12,
        "costType": "CPM",
        "costPerUnit": {"currencyCode": currency, "microAmount": 1_000_000},
        "primaryGoal": {"goalType": "NONE"},
        "creativeRotationType": "EVEN",
        "startDateTimeType": "IMMEDIATELY",
        "endDateTime": {
            "date": {"year": end.year, "month": end.month, "day": end.day},
            "hour": 23,
            "minute": 59,
            "second": 0,
            "timeZoneId": time_zone,
        },
    }


OWNED_READS = {
    "order": ("OrderService", "getOrdersByStatement"),
    "line-item": ("LineItemService", "getLineItemsByStatement"),
    "association": ("LineItemCreativeAssociationService", "getLineItemCreativeAssociationsByStatement"),
    "creative": ("CreativeService", "getCreativesByStatement"),
}


@dataclass(frozen=True)
class GamRead:
    """An actual read result and its requested statement, before any projection."""

    service: str
    operation: str
    statement: dict[str, Any]
    response: Any


@dataclass(frozen=True)
class RawGamCensus:
    """Full held values by entity kind, with all ordered native page observations."""

    objects: dict[str, tuple[Any, ...]]
    reads: tuple[GamRead, ...]
    native_operations: tuple[CapturedOperation, ...] | None = None


def _owned_id(value: str | int) -> str:
    """Only declared GAM long-ID fields pass here; nested schema strings stay raw."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError("expected a positive GAM long ID")
    if re.fullmatch(r"[0-9]+", str(value)) is None or not 0 < int(value) < 2**63:
        raise ValueError("expected a positive GAM long ID")
    return str(int(value))


def _owned_ids(values: Sequence[str | int]) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        raise ValueError("expected a sequence of GAM IDs")
    return tuple(dict.fromkeys(_owned_id(value) for value in values))


def _field(value: Any, name: str) -> Any:
    try:
        return value[name]
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError("missing owned-state field") from error


def _read_pages(
    call: Callable[[str, str, dict[str, Any]], Any],
    service: str,
    operation: str,
    where: str,
    *,
    page_size: int = 500,
    reads: list[GamRead] | None = None,
) -> list[Any]:
    """Retain response order; a short page advances by its actual count."""
    from googleads import ad_manager

    statement = ad_manager.StatementBuilder(limit=page_size).Where(where)
    if " ORDER BY " not in where:
        statement.OrderBy("id", ascending=True)
    found: list[Any] = []
    expected_total: int | None = None
    while True:
        submitted = copy.deepcopy(statement.ToStatement())
        page = call(service, operation, copy.deepcopy(submitted))
        if reads is not None:
            reads.append(GamRead(service, operation, submitted, page))
        total, start = _field(page, "totalResultSetSize"), _field(page, "startIndex")
        if type(total) is not int or type(start) is not int or total < 0 or start != statement.offset:
            raise ValueError("missing or inconsistent GAM page metadata")
        if expected_total is not None and total != expected_total:
            raise ValueError("GAM page count changed during read")
        expected_total = total
        values = _field(page, "results")
        if values is not None and not isinstance(values, (list, tuple)):
            raise ValueError("invalid GAM page results")
        results = list(values or [])
        next_offset = start + len(results)
        if len(results) > page_size or next_offset > total or not results and next_offset != total:
            raise ValueError("stalled or inconsistent GAM page")
        found.extend(results)
        if next_offset == total:
            return found
        statement.offset = next_offset


def read_owned_state(
    call: Callable[[str, str, dict[str, Any]], Any],
    *,
    prefix: str,
    advertiser_id: str | int,
    given_creative_ids: Sequence[str | int] = (),
    recorded_creative_ids: Sequence[str | int] = (),
    writer_created_ids: Mapping[str, Sequence[str | int]] | None = None,
    page_size: int = 500,
    observation_dir: Path | None = None,
) -> RawGamCensus:
    """Read complete observable membership, retaining actual SDK values and order.

    An unrecorded/unassociated creative with no witnessed returned ID remains
    unobservable. This read window does not establish writer quiescence. Parsed
    SDK defaults are not wire facts; requested native operations retain the XML.
    Writer IDs name orders, line items or creatives; associations have composite
    keys and are discovered through the owned line items.
    """
    if not isinstance(prefix, str) or re.fullmatch(r"[A-Za-z0-9-]+", prefix) is None:
        raise ValueError("invalid owned-state prefix")
    if type(page_size) is not int or page_size <= 0:
        raise ValueError("invalid GAM page size")
    advertiser = _owned_id(advertiser_id)
    creative_ids = dict.fromkeys((*_owned_ids(given_creative_ids), *_owned_ids(recorded_creative_ids)))
    if writer_created_ids is not None and not isinstance(writer_created_ids, Mapping):
        raise ValueError("expected typed writer-created IDs")
    writer_ids = {kind: _owned_ids(ids) for kind, ids in (writer_created_ids or {}).items()}
    if set(writer_ids) - {"order", "line-item", "creative"}:
        raise ValueError("unsupported writer-created ID kind")
    creative_ids.update(dict.fromkeys(writer_ids.get("creative", ())))
    objects: dict[str, list[Any]] = {kind: [] for kind in OWNED_READS}
    seen: dict[str, set[Any]] = {kind: set() for kind in OWNED_READS}
    reads: list[GamRead] = []

    def include(kind: str, where: str, *, expected_ids: set[str] | None = None) -> None:
        service, operation = OWNED_READS[kind]
        rows = _read_pages(call, service, operation, where, page_size=page_size, reads=reads)
        found = set()
        for row in rows:
            key: str | tuple[str, str]
            if kind == "association":
                key = (_owned_id(_field(row, "lineItemId")), _owned_id(_field(row, "creativeId")))
                if key[0] not in seen["line-item"]:
                    raise ValueError("association belongs to an unowned line item")
            else:
                key = _owned_id(_field(row, "id"))
                if expected_ids is not None and key not in expected_ids:
                    raise ValueError("unrequested owned-state object")
                if kind in {"order", "creative"} and _owned_id(_field(row, "advertiserId")) != advertiser:
                    raise ValueError("object belongs to another advertiser")
                if kind == "order":
                    name = _field(row, "name")
                    if not isinstance(name, str) or not name.startswith(prefix):
                        raise ValueError("order belongs to another prefix")
                if kind == "line-item" and _owned_id(_field(row, "orderId")) not in seen["order"]:
                    raise ValueError("line item belongs to an unowned order")
            if key in seen[kind]:
                raise ValueError("duplicate owned-state object")
            seen[kind].add(key)
            found.add(key)
            objects[kind].append(row)
        if expected_ids is not None and found != expected_ids:
            raise ValueError("requested owned-state object is missing")

    from tests.helpers.gam_capture import CaptureError, observe_sdk, read_capture
    from tests.helpers.gam_wsdl import decode_body

    observation = (
        observe_sdk(observation_dir, "owned-census", writer_id="census")
        if observation_dir is not None
        else nullcontext()
    )
    with observation:
        include("order", f"name LIKE '{prefix}%'")
        for kind in ("order", "line-item"):
            extra = tuple(identifier for identifier in writer_ids.get(kind, ()) if identifier not in seen[kind])
            if extra:
                include(kind, f"id IN ({','.join(extra)})", expected_ids=set(extra))
            if kind == "order" and objects["order"]:
                ids = ",".join(_owned_id(_field(row, "id")) for row in objects["order"])
                include("line-item", f"orderId IN ({ids})")
        if objects["line-item"]:
            ids = ",".join(_owned_id(_field(row, "id")) for row in objects["line-item"])
            include("association", f"lineItemId IN ({ids}) ORDER BY lineItemId ASC")
        creative_ids.update(dict.fromkeys(_owned_id(_field(row, "creativeId")) for row in objects["association"]))
        if creative_ids:
            include("creative", f"id IN ({','.join(creative_ids)})", expected_ids=set(creative_ids))
    native: tuple[CapturedOperation, ...] | None = None
    if observation_dir is not None:
        native = tuple(read_capture(observation_dir, "owned-census", writer_id="census", writer="support"))
        if len(native) != len(reads):
            raise CaptureError("native operations do not match owned reads")
        for operation, read in zip(native, reads, strict=True):
            if operation.fault or not 200 <= operation.http_status < 300:
                raise CaptureError("native owned read did not succeed")
            if (operation.service, operation.operation) != (read.service, read.operation):
                raise CaptureError("native operation does not match owned read")
            decoded = decode_body(operation.service, operation.operation, operation.request_body)
            if _field(_field(decoded.value, "filterStatement"), "query") != read.statement["query"]:
                raise CaptureError("native statement does not match owned read")
    return RawGamCensus({kind: tuple(rows) for kind, rows in objects.items()}, tuple(reads), native)


class ConfiguredGamNetwork:
    """The configured GAM network the suite books against, for one scenario: its client, its name prefix, its ids."""

    def __init__(self, network: GamSuiteNetwork, *, manager: Any = None) -> None:
        """*manager* is the network's GAM client manager; without one it is built from the network's key."""
        from scripts.gam_prerequisites_check import network_client_manager

        self.network = network
        self.observe_fixture_write: Callable[[], AbstractContextManager[None]] = nullcontext
        self.prefix = f"{RUN_PREFIX}-{uuid.uuid4().hex[:6]}"
        self._manager = network_client_manager(network) if manager is None else manager
        #: The id the scenario wrote, by the network's id for the object it names.
        self._scenario_ids: dict[str, str | int] = {}
        #: The ids of the objects this harness created for a Given.
        self._harness_ids: set[str] = set()
        #: The network's creative template for each template id a scenario named.
        self._templates: dict[str, str] = {}
        #: Given creative IDs are typed separately from Given order/line IDs.
        self._given_creative_ids: list[str] = []
        user = self._service("UserService").getCurrentUser()
        #: The service account's own user: the trafficker the adapter resolves when none is configured.
        self.trafficker_id = str(user["id"])
        current = self._service("NetworkService").getCurrentNetwork()
        self._time_zone = str(current["timeZone"])
        self._currency = str(current["currencyCode"])
        # A record of the network this scenario ran against, compared with nothing.
        logger.info("GAM e2e scenario %s on configured network %s", self.prefix, network.network_code)

    def name(self, network_id: str, scenario_id: str | int) -> None:
        """Report the network's *network_id* under the id the scenario wrote for it.

        An ``int`` *scenario_id* is reported as one, for an id a Then compares with its type.
        """
        self._scenario_ids[str(network_id)] = scenario_id

    def _service(self, name: str) -> Any:
        return self._manager.get_service(name)

    def _call(self, service: str, operation: str, statement: dict[str, Any]) -> Any:
        from tests.helpers.gam_capture import fixture_read

        with fixture_read():
            return getattr(self._service(service), operation)(statement)

    def _select(self, service: str, method: str, where: str) -> list[Any]:
        """Every object answered for *where*, with complete validated pagination."""
        return _read_pages(self._call, service, method, where)

    def directory_user(self) -> Any:
        (user,) = self._select("UserService", "getUsersByStatement", f"id = {int(self.trafficker_id)}")
        return user

    def directory_network(self) -> Any:
        networks = self._service("NetworkService").getAllNetworks()
        (network,) = (row for row in networks if row["networkCode"] == self.network.network_code)
        return network

    def raw_census(
        self,
        *,
        recorded_creative_ids: Sequence[str | int] = (),
        writer_created_ids: Mapping[str, Sequence[str | int]] | None = None,
        page_size: int = 500,
        observation_dir: Path,
    ) -> RawGamCensus:
        """Unprojected held state, including Given objects and witnessed creates."""
        return read_owned_state(
            self._call,
            prefix=self.prefix,
            advertiser_id=self.network.advertiser_id,
            given_creative_ids=self._given_creative_ids,
            recorded_creative_ids=recorded_creative_ids,
            writer_created_ids=writer_created_ids,
            page_size=page_size,
            observation_dir=observation_dir,
        )

    def _orders(self) -> list[Any]:
        return self._select("OrderService", "getOrdersByStatement", f"name LIKE '{self.prefix}%'")

    def _line_items(self, order_ids: Iterable[str]) -> list[Any]:
        """The orders' line items in the order the network created them (ascending id).

        A statement with no ORDER BY comes back in no defined order, so a Then reading
        "in package order" passed or failed by chance. The seller creates one line item per
        ``createLineItems`` call, package by package, and the network assigns ids in
        creation order.
        """
        ids = ",".join(order_ids)
        return (
            self._select("LineItemService", "getLineItemsByStatement", f"orderId IN ({ids}) ORDER BY id ASC")
            if ids
            else []
        )

    def _scenario_named(self, objects: Sequence[Any]) -> list[dict[str, Any]]:
        return scenario_named(objects, self._scenario_ids)

    def created(self, service: str, method: str, *, recorded_creative_ids: Sequence[str]) -> list[dict[str, Any]]:
        """What the seller created through ``service.method``, as the network holds it now.

        *recorded_creative_ids* are the GAM ids the seller recorded on the tenant's creatives.
        """
        from tests.harness._realize import E2EUnsupportedSetup

        subject = _READ_BACK.get((service, method))
        if subject is None:
            raise E2EUnsupportedSetup(
                f"a real network keeps no record of what the seller sent it through {service}.{method}, "
                "only of what it holds"
            )
        orders = self._orders()
        if subject == "orders":
            return self._scenario_named([o for o in orders if str(o["id"]) not in self._harness_ids])
        line_items = self._line_items(str(o["id"]) for o in orders)
        if subject == "line_items":
            return self._scenario_named([li for li in line_items if str(li["id"]) not in self._harness_ids])
        if subject == "creatives":
            ids = ",".join(i for i in recorded_creative_ids if i not in self._harness_ids)
            return self._scenario_named(
                self._select("CreativeService", "getCreativesByStatement", f"id IN ({ids})") if ids else []
            )
        line_item_ids = ",".join(str(li["id"]) for li in line_items)
        if not line_item_ids:
            return []
        return self._scenario_named(
            self._select(
                "LineItemCreativeAssociationService",
                "getLineItemCreativeAssociationsByStatement",
                f"lineItemId IN ({line_item_ids}) ORDER BY lineItemId ASC",
            )
        )

    def line_item(self, scenario_id: str) -> dict[str, Any]:
        """The line item the scenario named *scenario_id*, as the network holds it now."""
        (network_id,) = [network for network, named in self._scenario_ids.items() if named == scenario_id]
        (item,) = self._select("LineItemService", "getLineItemsByStatement", f"id = {int(network_id)}")
        return self._scenario_named([item])[0]

    def book(self, *, order_id: str, line_items: Sequence[tuple[str, tuple[int, int]]]) -> tuple[str, dict[str, str]]:
        """An order of the configured advertiser, with one line item per (scenario id, size), on the network.

        The network's ids, named under the scenario's: the order's, and each line item's by
        its scenario id. A line item accepts creatives of its size, on the configured ad unit,
        over a flight that starts now and ends in 30 days.
        """
        with self.observe_fixture_write():
            (order,) = self._service("OrderService").createOrders(
                [
                    {
                        "name": f"{self.prefix} booked {order_id}",
                        "advertiserId": self.network.advertiser_id,
                        "traffickerId": self.trafficker_id,
                    }
                ]
            )
            end = datetime.now(ZoneInfo(self._time_zone)) + timedelta(days=30)
            created = self._service("LineItemService").createLineItems(
                [
                    line_item_payload(
                        name=f"{self.prefix} booked {line_item_id}",
                        order_id=order["id"],
                        ad_unit_id=self.network.ad_unit_ids[0],
                        currency=self._currency,
                        time_zone=self._time_zone,
                        end=end,
                        width=width,
                        height=height,
                    )
                    for line_item_id, (width, height) in line_items
                ]
            )
        booked = {scenario_id: str(item["id"]) for (scenario_id, _), item in zip(line_items, created, strict=True)}
        self._harness_ids |= {str(order["id"]), *booked.values()}
        self.name(str(order["id"]), order_id)
        for scenario_id, network_id in booked.items():
            self.name(network_id, scenario_id)
        return str(order["id"]), booked

    def hold_creative(self, *, creative_id: str, image_url: str) -> str:
        """A 300x250 image creative of the configured advertiser the network already holds, named *creative_id*."""
        with self.observe_fixture_write():
            (creative,) = self._service("CreativeService").createCreatives(
                [
                    {
                        "xsi_type": "ImageRedirectCreative",
                        "name": f"{self.prefix} held {creative_id}",
                        "advertiserId": self.network.advertiser_id,
                        "size": {"width": 300, "height": 250, "isAspectRatio": False},
                        "imageUrl": image_url,
                        "destinationUrl": image_url,
                    }
                ]
            )
        self._harness_ids.add(str(creative["id"]))
        self._given_creative_ids.append(str(creative["id"]))
        self.name(str(creative["id"]), creative_id)
        return str(creative["id"])

    def hold_template(self, *, template_id: str) -> str:
        """A native creative template the network holds, named *template_id*: its id on the network.

        The Ad Manager API creates no creative template (v202602: ``CreativeTemplateService``
        "Provides methods for retrieving CreativeTemplate objects", and
        ``getCreativeTemplatesByStatement`` is its one operation), so the template is one the
        network already holds: the first ACTIVE one, in id order, that is native-eligible
        (``CreativeTemplate.isNativeEligible``) and that no other id of the scenario names. A
        placeholder's ``creativeTemplateId`` is "The native creative template ID". Read back,
        it is reported under the scenario's id as the integer GAM holds it as.

        A network with no such template left fails the scenario here, by name: it needs one
        native creative template for each template id a scenario states.
        """
        if template_id not in self._templates:
            named = set(self._templates.values())
            held = [
                str(template["id"])
                for template in self._select(
                    "CreativeTemplateService", "getCreativeTemplatesByStatement", "status = 'ACTIVE'"
                )
                if template["isNativeEligible"] and str(template["id"]) not in named
            ]
            assert held, (
                f"the configured GAM network {self.network.network_code} holds no ACTIVE native-eligible creative "
                f"template to name {template_id!r} ({len(named)} already named): the API creates none, so add a "
                "native format to the network"
            )
            self._templates[template_id] = held[0]
            self.name(held[0], int(template_id))
        return self._templates[template_id]

    def archive(self) -> None:
        """Archive the scenario's orders and their line items: the network's own cleanup."""
        from googleads import ad_manager

        order_ids = ",".join(str(order["id"]) for order in self._orders())
        if not order_ids:
            return
        self._service("LineItemService").performLineItemAction(
            {"xsi_type": "ArchiveLineItems"},
            ad_manager.StatementBuilder().Where(f"orderId IN ({order_ids})").ToStatement(),
        )
        self._service("OrderService").performOrderAction(
            {"xsi_type": "ArchiveOrders"}, ad_manager.StatementBuilder().Where(f"id IN ({order_ids})").ToStatement()
        )
