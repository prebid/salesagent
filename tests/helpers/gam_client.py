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
import hashlib
import io
import itertools
import json
import re
import secrets
from calendar import monthrange
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

from googleads import ad_manager
from googleads.errors import GoogleAdsServerFault
from pydantic import TypeAdapter
from typing_extensions import TypedDict
from zeep.xsd.valueobjects import CompoundValue

from src.adapters.gam.utils.formatters import format_datetime_for_gam
from src.adapters.gam_orders_discovery import safe_parse_gam_datetime
from src.adapters.google_ad_manager import GoogleAdManager
from src.core.schemas import Principal
from src.core.security.egress.response import OutboundResult
from src.core.traffic_carrier import AdapterCreativeAsset, CreativeToTraffic, TagUrlRepresentation, TrafficSize
from tests.helpers.gam_wsdl import (
    MODELED_OPERATIONS,
    _service_schema,
    selected_version,
    validated_fault,
    validated_order_name_conflict,
    validated_service,
)


class SoapObject(dict):
    """A GAM (Zeep) object stand-in: production reads these by key AND by attribute."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


class _UserMetadata(TypedDict):
    name: str
    email: str
    roleId: int
    roleName: str
    isActive: bool
    isServiceAccount: bool


class _NetworkMetadata(TypedDict):
    displayName: str
    networkCode: str
    propertyCode: str
    timeZone: str
    currencyCode: str
    effectiveRootAdUnitId: str
    isTest: bool


@dataclass(frozen=True)
class GamReferenceProfile:
    """Static directory fields shared by the two fixtures. Each allocates its own IDs."""

    user: _UserMetadata
    network: _NetworkMetadata

    @classmethod
    def from_directory(cls, *, user: Mapping[str, object], network: Mapping[str, object]) -> GamReferenceProfile:
        return cls(
            TypeAdapter(_UserMetadata).validate_python(user, strict=True),
            TypeAdapter(_NetworkMetadata).validate_python(network, strict=True),
        )


def _current_user(identifier: str, metadata: _UserMetadata) -> CompoundValue:
    proxy, _ = _service_schema("UserService", selected_version())
    user_type = proxy.zeep_client.get_type(f"{{{proxy._GetBindingNamespace()}}}User")
    fields = {"id": int(identifier), **metadata}
    user = user_type(**fields)
    # Zeep populates defaults for all optional fields. This stand-in answered only
    # the fields above, and the response comparison grades field presence.
    for absent in set(user) - fields.keys():
        del user[absent]
    return user


def _bound(statement: Mapping[str, Any]) -> dict[str, str]:
    """The bind variables of a PQL *statement* GAM was sent, by name, each value as text."""
    return {v["key"]: str(v["value"]["value"]) for v in statement.get("values") or []}


_PQL_FIELDS = {
    "order": frozenset({"id", "name", "advertiserId", "status"}),
    "line": frozenset({"id", "name", "orderId", "externalId", "status"}),
    "creative": frozenset({"id", "name", "advertiserId"}),
    "association": frozenset({"lineItemId", "creativeId", "status"}),
    "createCustomTargetingKeys": frozenset({"id", "name", "status"}),
    "createCustomTargetingValues": frozenset({"id", "name", "customTargetingKeyId", "status"}),
}


def _query_parts(statement: Mapping[str, object]) -> tuple[str, re.Match[str]]:
    query = str(statement.get("query") or "").strip()
    start = re.search(r"(?:^|\s)(?:ORDER\s+BY|LIMIT|OFFSET)\b", query, re.I)
    predicate = query[: start.start()] if start else query
    tail = query[start.start() :] if start else ""
    suffix = re.fullmatch(
        r"(?:\s+ORDER\s+BY\s+(?P<field>\w+)(?:\s+(?P<direction>ASC|DESC))?)?"
        r"(?:\s+LIMIT\s+(?P<limit>\d+))?(?:\s+OFFSET\s+(?P<offset>\d+))?\s*",
        " " + tail.strip(),
        re.I,
    )
    if suffix is None:
        raise NotImplementedError(f"unsupported GAM stand-in PQL suffix: {tail}")
    return re.sub(r"^WHERE\s+", "", predicate.strip(), flags=re.I), suffix


def _query_field(name: str, fields: frozenset[str]) -> str:
    field = next((field for field in fields if field.casefold() == name.casefold()), None)
    if field is None:
        raise NotImplementedError(f"unsupported GAM stand-in PQL field: {name}")
    return field


def _matching(
    held: Sequence[SoapObject], statement: Mapping[str, object], *, fields: frozenset[str]
) -> list[SoapObject]:
    """The case-backed PQL subset: AND of =/IN/LIKE, binds, ordering and pages.

    This is not a general PQL engine: an unsupported predicate is explicit rather
    than silently returning every held object. Only predicates used by cases and
    current harness callers belong here.
    """
    bound = _bound(statement)
    predicate, suffix = _query_parts(statement)
    selected = list(held)
    token = r"(?:'(?:\\.|[^'\\])*'|:[A-Za-z]\w*|-?\d+)"
    pattern = re.compile(r"(\w+)\s*(=|IN|LIKE)\s*(\([^)]*\)|" + token + r")", re.I)
    consumed = 0
    for match in pattern.finditer(predicate):
        separator = predicate[consumed : match.start()].strip()
        if separator.upper() != ("AND" if consumed else ""):
            raise NotImplementedError(f"unsupported GAM stand-in PQL predicate: {predicate}")
        field, operation, value = match.groups()
        field = _query_field(field, fields)

        def resolved(text: str) -> str:
            text = text.strip()
            if text.startswith(":"):
                return bound[text[1:]]
            if text.startswith("'"):
                return re.sub(r"\\(.)", r"\1", text[1:-1])
            return text

        if operation.upper() == "IN":
            contents = value[1:-1].strip() if value.startswith("(") and value.endswith(")") else ""
            if re.fullmatch(token + r"(?:\s*,\s*" + token + r")*", contents) is None:
                raise NotImplementedError(f"unsupported GAM stand-in PQL IN list: {value}")
            expected = [resolved(item) for item in re.findall(token, contents)]
        else:
            if re.fullmatch(token, value) is None:
                raise NotImplementedError(f"unsupported GAM stand-in PQL value: {value}")
            expected = [resolved(value)]
        if operation.upper() == "LIKE":
            regex = re.escape(expected[0]).replace("%", ".*").replace("_", ".")
            selected = [item for item in selected if re.fullmatch(regex, str(item.get(field, "")))]
        else:
            selected = [item for item in selected if str(item.get(field)) in expected]
        consumed = match.end()
    if predicate[consumed:].strip():
        raise NotImplementedError(f"unsupported GAM stand-in PQL predicate: {predicate}")
    if suffix.group("field"):
        field = _query_field(suffix.group("field"), fields)

        def sort_key(item: SoapObject) -> tuple[int, int | str]:
            value = str(item.get(field, ""))
            return (0, int(value)) if value.isdigit() else (1, value)

        selected.sort(key=sort_key, reverse=(suffix.group("direction") or "ASC").upper() == "DESC")
    return selected


def _page(held: Sequence[SoapObject], statement: Mapping[str, object], *, fields: frozenset[str]) -> SoapObject:
    selected = _matching(held, statement, fields=fields)
    _, suffix = _query_parts(statement)
    start = int(suffix.group("offset") or 0)
    stop = start + int(suffix.group("limit")) if suffix.group("limit") is not None else len(selected)
    return SoapObject(results=deepcopy(selected[start:stop]), totalResultSetSize=len(selected), startIndex=start)


def _size_signature(size: Mapping[str, object]) -> tuple[object, object, object]:
    """The three Size fields, including its schema default for isAspectRatio."""
    return size.get("width"), size.get("height"), size.get("isAspectRatio", False)


def _image_content(creative: Mapping[str, object]) -> dict[str, object]:
    """The creative-updates case observes a stable write time on an unchanged image resend."""
    return {key: value for key, value in creative.items() if key not in {"id", "previewUrl", "lastModifiedDateTime"}}


def _entity_key(value: Mapping[str, object], fields: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(str(value[field]) for field in fields)


def _update_held(
    held: list[SoapObject],
    objects: list[Any],
    *,
    readonly: tuple[str, ...] = (),
    immutable: tuple[str, ...] = (),
    service: str = "LineItemService",
    key_fields: tuple[str, ...] = ("id",),
) -> list[SoapObject]:
    """Validate the entire batch before replacing any held value; preserve readonly fields."""
    by_id = {_entity_key(item, key_fields): item for item in held}
    for index, obj in enumerate(objects):
        item = by_id.get(_entity_key(obj, key_fields))
        prefix = "lineItem" if service == "LineItemService" else ""
        if item is None:
            if key_fields != ("id",):
                raise NotImplementedError("no observed rule for updating an unknown association pair")
            raise gam_fault("CommonError.NOT_FOUND", service=service, field_path=f"{prefix}[{index}].id")
        for key in immutable:
            if key in obj and key in item:
                before = item[key]
                after = obj[key]
                if key == "size":
                    # Size.isAspectRatio defaults false; absence does not change size.
                    before = _size_signature(before)
                    after = _size_signature(after)
                if before != after:
                    raise gam_fault("CommonError.CANNOT_UPDATE", service=service, field_path=f"{prefix}[{index}].{key}")
    answered = []
    for obj in objects:
        item = by_id[_entity_key(obj, key_fields)]
        kept = {key: item[key] for key in (*readonly, *immutable) if key in item}
        item.clear()
        item.update(deepcopy({key: value for key, value in obj.items() if key not in (*readonly, *immutable)}), **kept)
        answered.append(SoapObject(deepcopy(item)))
    return answered


def gam_line_item(
    name: str, *, item_id: str = "1001", sizes: tuple[tuple[int, int], ...] = ((728, 90),), order_id: str | None = None
) -> SoapObject:
    """One line item in a GAM order, carrying the creative sizes it accepts."""
    return SoapObject(
        name=name,
        id=item_id,
        **({"orderId": order_id} if order_id is not None else {}),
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
STAND_IN_NETWORK_CODE = "123456"

#: The GAM user the stand-in client signs in as when a test states none.
STAND_IN_CURRENT_USER_ID = "2000009"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _empty_order_flight(now: datetime, zone: str) -> tuple[dict[str, Any], dict[str, Any]]:
    # booking-clock-and-flight: the next whole hour on the network's clock.
    start = now.astimezone(ZoneInfo(zone)).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    year = start.year + 1
    end = start.replace(year=year, day=min(start.day, monthrange(year, start.month)[1]))
    return format_datetime_for_gam(start, zone), format_datetime_for_gam(end, zone)


def _booked_line_budget(line: SoapObject) -> int | None:
    """Budgets observed for PRICE_PRIORITY and guaranteed CPM lifetime impressions."""
    goal = line.get("primaryGoal") or {}
    daily = line.get("lineItemType") == "PRICE_PRIORITY" and goal.get("goalType") == "DAILY"
    if line.get("lineItemType") == "PRICE_PRIORITY" and not daily:
        return 0
    if not daily and (line.get("lineItemType") != "STANDARD" or goal.get("goalType") != "LIFETIME"):
        return None
    if line.get("costType") != "CPM" or goal.get("unitType") != "IMPRESSIONS":
        return None
    units = goal.get("units")
    rate = (line.get("costPerUnit") or {}).get("microAmount")
    if not isinstance(units, int) or not isinstance(rate, int):
        return None
    if daily:
        start = safe_parse_gam_datetime(line.get("startDateTime"))
        end = safe_parse_gam_datetime(line.get("endDateTime"))
        if start is None or end is None:
            return None
        units *= (end.date() - start.date()).days + 1
    micros, remainder = divmod(units * rate, 1000)
    # booked-standard-lines covers whole micros. Fractional-micro rounding is unobserved.
    return micros if remainder == 0 else None


@cache
def _observed_locations() -> dict[str, dict[str, Any]]:
    path = Path(__file__).parents[1] / "fixtures/gam_contracts/line-location-metadata.json"
    return json.loads(path.read_text())


def _display_line_defaults(line: SoapObject) -> None:
    """Browser defaults observed by the booked-display and booked-standard cases."""
    if line.get("environmentType", "BROWSER") != "BROWSER":
        return
    defaults = {
        "unlimitedEndDateTime": False,
        "deliveryRateType": "FRONTLOADED",
        "deliveryForecastSource": "HISTORICAL",
        "roadblockingType": "ONE_OR_MORE",
        "skippableAdType": "DISABLED",
        "discountType": "PERCENTAGE",
        "discount": 0.0,
        "contractedUnitsBought": 0,
        "environmentType": "BROWSER",
        "companionDeliveryOption": "UNKNOWN",
        "allowOverbook": False,
        "skipInventoryCheck": False,
        "skipCrossSellingRuleWarningChecks": False,
        "reserveAtCreation": False,
        "webPropertyCode": "",
        "disableSameAdvertiserCompetitiveExclusion": False,
        "competitiveConstraintScope": "POD",
        "isMissingCreatives": False,
        "youtubeKidsRestricted": False,
        "videoMaxDuration": 0,
        "childContentEligibility": "DISALLOWED",
        "repeatedCreativeServingEnabled": False,
    }
    for key, default in defaults.items():
        line.setdefault(key, default)
    if "startDateTime" in line:
        line.setdefault("startDateTimeType", "USE_START_DATE_TIME")
    for placeholder in line.get("creativePlaceholders", []):
        if "size" in placeholder:
            placeholder["size"].setdefault("isAspectRatio", False)
        placeholder.setdefault("expectedCreativeCount", 1)
        placeholder.setdefault("creativeSizeType", "PIXEL")
        placeholder.setdefault("isAmpOnly", False)
    if "targeting" in line:
        # The approved-order SOAP body carries this empty element on create and read.
        line["targeting"].setdefault("requestPlatformTargeting", {})
        geo = line["targeting"].get("geoTargeting", {})
        for field in ("targetedLocations", "excludedLocations"):
            for location in geo.get(field, []):
                location.update(_observed_locations().get(str(location["id"]), {}))


def gam_fault(reason: str, *, service: str = "NetworkService", field_path: str = "") -> GoogleAdsServerFault:
    """Explicitly inject a typed SDK fault validated against the selected service WSDL."""
    return validated_fault(service, reason, field_path=field_path)


def stub_gam_client(
    *,
    line_items: tuple[SoapObject, ...] | list[SoapObject] = (),
    network_time_zone: str = STAND_IN_NETWORK_TIME_ZONE,
    network_fault: str | None = None,
    reference_profile: GamReferenceProfile | None = None,
    clock: Callable[[], datetime] = _utc_now,
    current_user_id: str = STAND_IN_CURRENT_USER_ID,
    current_user_fault: str | None = None,
    custom_targeting_values: dict[tuple[int, str], int] | None = None,
    all_networks: tuple[SoapObject, ...] = (),
    price_priority_refusals: tuple[int, ...] = (),
    refuse_duplicate_orders: bool = False,
) -> MagicMock:
    """An ``AdManagerClient`` stand-in: one recorded GAM network.

    ``GetService(name)`` returns the same stand-in for a supported name for the life of
    the client. Calls are packed by the selected SDK and validated against its local
    WSDL before any answer or state mutation. Unsupported services/operations and
    explicit version mismatches fail loudly. Configured answers:

    * Custom targeting uses held keys/values plus explicitly seeded values. The shared
      query seam accepts named bindings; the naturally rejected backslash-quoted form
      raises its observed typed syntax error. Owned key/value create/read/delete behavior
      is exercised by the paired lifecycle case.

    * ``NetworkService.getCurrentNetwork`` answers a network whose ``timeZone`` is
      ``network_time_zone``, fixture currency USD and fixture network code. An unknown field raises ``AttributeError``, so a new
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
    * Order and line-item action counts reflect matched held objects. Approval/pause/resume
      behavior is grounded in the paired selected-version cases; unsupported actions fail explicitly.
    * ``price_priority_refusals`` is an explicit finite network profile, not a global
      priority range or permission rule. Its requested PRICE_PRIORITY values refuse on
      create/update as observed; an empty profile imposes no such restriction.
    * ``refuse_duplicate_orders`` opts into the selected-version b9a59d93 singleton
      observation for a repeated (name, advertiserId). It raises the WSDL-valid
      reasonless UniqueError, preserving errorString/fieldPath/trigger. The default
      is off; this does not assert uniqueness across advertisers or within a batch.
    * Creates retain deep snapshots; ordinary entities have numeric IDs, while associations
      are keyed by (lineItemId, creativeId), with ACTIVE as their observed initial status.
      ``client.refused_line_items`` explicitly injects validated association faults.
    * Creative updates validate the whole batch before writing and preserve immutable
      size, with the selected-version case's typed refusal on a size change. Modification
      stamps use an ordinal fixture clock: its +1s step is test determinism, not a vendor
      timing law. Explicit update faults are validated before use.
    * Association actions and reads use the same case-backed PQL subset as other held
      objects: AND of equality/IN/LIKE predicates, bind variables, ordering and pages.
      Unrecognized predicates fail explicitly. Reads return deep snapshots.

    Ceilings:

    * A test must not drive the adapter's background approval path
      (``google_ad_manager.py`` starts it when the in-request approval fails): its daemon
      thread polls for minutes and can construct a client after the test has released the
      patch. The ``numChanges: 1`` answer keeps the in-request approval on its success
      branch, so the thread is not started.
    """
    ids = itertools.count(9000001)
    profile = reference_profile or GamReferenceProfile(
        user={
            "name": "Stand-in trafficker",
            "email": "trafficker@example.invalid",
            "roleId": 3100009,
            "roleName": "Administrator",
            "isActive": True,
            "isServiceAccount": False,
        },
        network={
            "displayName": "Stand-in network",
            "networkCode": STAND_IN_NETWORK_CODE,
            "propertyCode": "ca-pub-0000000000000001",
            "timeZone": network_time_zone,
            "currencyCode": "USD",
            "effectiveRootAdUnitId": "2190000",
            "isTest": True,
        },
    )
    network_currency = profile.network["currencyCode"]
    network_time_zone = profile.network["timeZone"]
    current_network = SoapObject(id=120001, **profile.network)
    created: dict[tuple[str, str], list[SoapObject]] = {}
    client = MagicMock()
    client.uploaded_assets = {}
    client.line_items = deepcopy(list(line_items))
    client.orders = []
    client.refused_line_items = {}
    client.creative_update_fault = None

    def _validate_line_priorities(objects: Sequence[Mapping[str, object]]) -> None:
        for index, obj in enumerate(objects):
            if obj.get("lineItemType") == "PRICE_PRIORITY" and obj.get("priority") in price_priority_refusals:
                raise gam_fault(
                    "LineItemError.INVALID_PRIORITY_FOR_LINE_ITEM_TYPE",
                    service="LineItemService",
                    field_path=f"lineItem[{index}].priority",
                )

    def _creative_fields(creative: SoapObject) -> None:
        kind = creative["xsi_type"]
        size = creative["size"]
        size.setdefault("isAspectRatio", False)
        creative.setdefault("adBadgingEnabled", kind == "Html5Creative")
        creative.setdefault("selfDeclaredEuropeanUnionPoliticalContent", False)
        creative["lastModifiedDateTime"] = format_datetime_for_gam(clock(), network_time_zone)
        if kind == "ImageRedirectCreative":
            creative.setdefault("destinationUrlType", "CLICK_TO_WEB")
            creative.setdefault("altText", "")
        else:
            creative.setdefault("sslScanResult", "UNSCANNED")
            creative.setdefault("sslManualOverride", "NO_OVERRIDE")
            creative.setdefault("lockedOrientation", "FREE_ORIENTATION")
            creative.setdefault("isSafeFrameCompatible", True)
            if kind == "ThirdPartyCreative":
                creative["expandedSnippet"] = creative["snippet"]
            else:
                creative.setdefault("overrideSize", False)
                asset = creative["html5Asset"]
                upload = asset.pop("assetByteArray", None)
                if upload is not None:
                    # Only this observed bundle has a paired transformed fileSize. GAM serves
                    # an expanded file, and never returns the bytes to the SDK.
                    if (
                        hashlib.sha256(upload).hexdigest()
                        != "85ac3b335df33e426309f0c5885d00d6533f30ebd551dfac51142293cd2f8286"
                    ):
                        raise NotImplementedError("unobserved GAM HTML5 upload")
                    asset["assetId"] = next(ids)
                    client.uploaded_assets[asset["assetId"]] = upload
                    asset_path = f"{current_network['id']}/{creative['advertiserId']}/{1000000000000 + next(ids)}"
                    asset.update(
                        fileSize=2922,
                        assetUrl=f"//s0.2mdn.net/dfp/{asset_path}/index.html",
                        size={"width": 1, "height": 1, "isAspectRatio": False},
                        imageDensity="ONE_TO_ONE",
                    )
                size = asset["size"]
        creative["previewUrl"] = (
            f"https://partner.googleadservices.com/gampad/ads?gct={secrets.token_urlsafe(96)}"
            f"&iu={profile.network['networkCode']}&gdfp_req=1&height={size['height']}&width={size['width']}"
            "&impl=ifr&sfv=1-0-46"
        )

    def _association_fields(association: SoapObject) -> None:
        for size in association.get("sizes", []):
            size.setdefault("isAspectRatio", False)
        association.setdefault("startDateTimeType", "USE_START_DATE_TIME")
        association["lastModifiedDateTime"] = format_datetime_for_gam(clock(), network_time_zone)

    def _creates(service: str, method: str) -> Callable[..., list[SoapObject]]:
        def _answer(objects: list[Any], *_args: Any, **_kwargs: Any) -> list[SoapObject]:
            if service == "OrderService" and refuse_duplicate_orders:
                if len(objects) != 1:
                    raise NotImplementedError("the observed duplicate-order profile covers singleton creates only")
                obj = objects[0]
                if any(
                    str(item.get("name")) == str(obj.get("name"))
                    and str(item.get("advertiserId")) == str(obj.get("advertiserId"))
                    for item in _held_orders()
                ):
                    raise validated_order_name_conflict(field_path="[0].name", trigger=str(obj["name"]))
            if service == "LineItemService":
                _validate_line_priorities(objects)
            for index, obj in enumerate(objects):
                if service == "LineItemService":
                    for slot in obj.get("creativePlaceholders", []):
                        has_template = slot.get("creativeTemplateId") is not None
                        if has_template and slot.get("creativeSizeType") in (None, "PIXEL"):
                            size = slot["size"]
                            raise validated_fault(
                                service,
                                "LineItemError.CANNOT_HAVE_CREATIVE_TEMPLATE",
                                field_path=f"lineItem[{index}].creativePlaceholders",
                                trigger=f"({slot.get('expectedCreativeCount', 1)}){size['width']}x{size['height']}",
                            )
                if service == "CreativeService" and obj.get("xsi_type") == "ImageRedirectCreative":
                    if obj.get("destinationUrlType") == "NONE":
                        raise gam_fault(
                            "CreativeError.DESTINATION_URL_TYPE_NOT_SUPPORTED",
                            service=service,
                            field_path=f"[{index}].destinationUrlType",
                        )
                    if not obj.get("destinationUrl"):
                        raise gam_fault(
                            "RequiredError.REQUIRED", service=service, field_path=f"[{index}].destinationUrl"
                        )
                    # Finite v202608 observations, not a purported DNS/URL validation algorithm.
                    if obj["destinationUrl"] in {
                        "https://example.com/",
                        "https://www.example.com/",
                        "https://example.org/",
                        "https://click.example.com/redirect?id=42",
                        "https://landing.test/",
                    }:
                        raise gam_fault(
                            "InvalidUrlError.INVALID_FORMAT", service=service, field_path=f"[{index}].destinationUrl"
                        )
            answered = []
            for obj in objects:
                answer = SoapObject(deepcopy(obj))
                if service == "LineItemCreativeAssociationService":
                    answer.setdefault("status", "ACTIVE")
                    _association_fields(answer)
                else:
                    answer["id"] = next(ids)
                if service in ("OrderService", "LineItemService"):
                    answer.setdefault("status", "DRAFT")
                if service == "OrderService":
                    now = clock()
                    start, end = _empty_order_flight(now, network_time_zone)
                    answer.setdefault("startDateTime", start)
                    answer.setdefault("endDateTime", end)
                    answer.setdefault("unlimitedEndDateTime", False)
                    answer["lastModifiedDateTime"] = format_datetime_for_gam(now, network_time_zone)
                    answer["lastModifiedByApp"] = "Prebid S"
                    # calculated-booking-fields: a new order has no delivered units or line budget.
                    answer.update(
                        creatorId=int(current_user_id),
                        totalBudget={"currencyCode": network_currency, "microAmount": 0},
                        totalClicksDelivered=0,
                        totalImpressionsDelivered=0,
                    )
                    answer.setdefault("currencyCode", network_currency)
                    answer.setdefault("externalOrderId", 0)
                    answer.setdefault("isProgrammatic", False)
                    answer.setdefault("isArchived", False)
                if (
                    service == "CreativeService"
                    and answer.get("xsi_type") in {"ImageRedirectCreative", "ThirdPartyCreative", "Html5Creative"}
                    and "size" in answer
                ):
                    _creative_fields(answer)
                if service == "CustomTargetingService":
                    answer.setdefault("status", "ACTIVE")
                if service == "LineItemService":
                    now = clock()
                    if answer.get("startDateTimeType") == "IMMEDIATELY":
                        answer["startDateTimeType"] = "USE_START_DATE_TIME"
                        start = now.replace(second=0, microsecond=0) + timedelta(minutes=2)
                        answer["startDateTime"] = format_datetime_for_gam(start, network_time_zone)
                    budget = _booked_line_budget(answer)
                    if budget is not None:
                        _display_line_defaults(answer)
                        stamp = format_datetime_for_gam(now, network_time_zone)
                        answer["creationDateTime"] = stamp
                        answer["lastModifiedDateTime"] = deepcopy(stamp)
                        answer["lastModifiedByApp"] = "Prebid S"
                        parent = next(
                            (order for order in _held_orders() if str(order["id"]) == str(answer.get("orderId"))), None
                        )
                        if parent is not None:
                            if "name" in parent:
                                answer["orderName"] = parent["name"]
                            # Paired draft and approved order controls exercise these two states.
                            if parent.get("status") in {"DRAFT", "APPROVED"}:
                                answer["status"] = "DRAFT" if parent["status"] == "DRAFT" else "INACTIVE"
                        answer["budget"] = {"currencyCode": network_currency, "microAmount": budget}
                        answer.setdefault("valueCostPerUnit", {"currencyCode": network_currency, "microAmount": 0})
                        answer.setdefault("isArchived", False)
                        answer.setdefault("autoExtensionDays", 0)
                        answer.setdefault("reservationStatus", "UNRESERVED")
                    answer.setdefault("priority", 12)
                    goal = answer.get("primaryGoal")
                    if goal and goal.get("goalType") == "NONE":
                        goal["units"] = -1
                        goal.setdefault("unitType", "IMPRESSIONS")
                answered.append(answer)
            created.setdefault((service, method), []).extend(answered)
            if service == "LineItemService":
                for line in answered:
                    _touch_line_parent(line, update_flight=True)
            elif service == "LineItemCreativeAssociationService":
                for association in answered:
                    _touch_associated_line(association)
            return deepcopy(answered)

        return _answer

    def _held_orders() -> list[SoapObject]:
        return [*client.orders, *created.get(("OrderService", "createOrders"), [])]

    def _held_line_items() -> list[SoapObject]:
        return [*client.line_items, *created.get(("LineItemService", "createLineItems"), [])]

    def _touch_line_parent(line: SoapObject, *, update_flight: bool = False) -> SoapObject | None:
        order_id = str(line.get("orderId"))
        order = next((item for item in _held_orders() if str(item["id"]) == order_id), None)
        stamp = line.get("lastModifiedDateTime")
        if order is None or stamp is None:
            return None
        order["lastModifiedDateTime"] = deepcopy(stamp)
        if update_flight:
            lines = [obj for obj in _held_line_items() if str(obj.get("orderId")) == order_id]
            for field, outer in (("startDateTime", min), ("endDateTime", max)):
                dates = [(safe_parse_gam_datetime(obj.get(field)), obj.get(field)) for obj in lines]
                complete = [(date, value) for date, value in dates if date is not None]
                if complete:
                    order[field] = deepcopy(outer(complete, key=lambda pair: pair[0])[1])
        return order

    def _touch_associated_line(association: SoapObject) -> None:
        for line in _held_line_items():
            if str(line["id"]) != str(association["lineItemId"]):
                continue
            line["lastModifiedDateTime"] = deepcopy(association["lastModifiedDateTime"])
            order = _touch_line_parent(line)
            if order is None or order["status"] != "APPROVED" or line.get("status") != "INACTIVE":
                continue
            start = safe_parse_gam_datetime(line.get("startDateTime"))
            written = safe_parse_gam_datetime(association["lastModifiedDateTime"])
            if association["status"] == "ACTIVE" and start is not None and written is not None and start > written:
                line["status"] = "READY"

    def _read_lines(statement: Mapping[str, object]) -> SoapObject:
        page = _page(_held_line_items(), statement, fields=_PQL_FIELDS["line"])
        for line in page["results"]:
            if line.get("environmentType") == "BROWSER" and "creationDateTime" in line:
                line.setdefault(
                    "stats",
                    {
                        "impressionsDelivered": 0,
                        "clicksDelivered": 0,
                        "videoCompletionsDelivered": 0,
                        "videoStartsDelivered": 0,
                        "viewableImpressionsDelivered": 0,
                    },
                )
        return page

    def _update_line_items(objects: list[Any], *_args: Any, **_kwargs: Any) -> list[SoapObject]:
        _validate_line_priorities(objects)
        return _update_held(_held_line_items(), objects, readonly=("status",))

    def _order_action(action: Mapping[str, Any], statement: Mapping[str, Any], *_a: Any, **_k: Any) -> SoapObject:
        held = _matching(_held_orders(), statement, fields=_PQL_FIELDS["order"])
        statuses = {"ApproveOrders": "APPROVED", "ApproveAndOverbookOrders": "APPROVED", "ArchiveOrders": None}
        status = statuses.get(action["xsi_type"])
        if action["xsi_type"] not in statuses:
            raise NotImplementedError(f"unmodeled GAM order action {action['xsi_type']}")
        for order in held:
            if status is None:
                order["isArchived"] = True
            elif order.get("status") != status:
                order["status"] = status
                stamp = format_datetime_for_gam(clock(), network_time_zone)
                order["lastModifiedDateTime"] = stamp
                lines = [item for item in _held_line_items() if str(item.get("orderId")) == str(order["id"])]
                for item in lines:
                    if item.get("status") == "DRAFT":
                        item["status"] = "INACTIVE"
                        if item.get("environmentType") == "BROWSER" and _booked_line_budget(item) is not None:
                            if item.get("lineItemType") == "STANDARD":
                                item["reservationStatus"] = "RESERVED"
                            item["lastModifiedDateTime"] = deepcopy(stamp)
        return SoapObject(numChanges=len(held))

    def _line_item_action(action: Mapping[str, object], statement: Mapping[str, object]) -> SoapObject:
        held = _matching(_held_line_items(), statement, fields=_PQL_FIELDS["line"])
        operation = action["xsi_type"]
        assert isinstance(operation, str)
        orders = {str(order["id"]): order for order in _held_orders()}
        for item in held:
            if operation in ("PauseLineItems", "ResumeLineItems"):
                order = orders.get(str(item.get("orderId")))
                if order is None or order.get("status") != "APPROVED":
                    raise gam_fault("LineItemOperationError.NOT_APPLICABLE", service="LineItemService", field_path="id")
                associations = created.get(
                    ("LineItemCreativeAssociationService", "createLineItemCreativeAssociations"), []
                )
                if operation == "ResumeLineItems" and not any(
                    str(a["lineItemId"]) == str(item["id"]) and a.get("status") == "ACTIVE" for a in associations
                ):
                    raise gam_fault(
                        "LineItemOperationError.HAS_NO_ACTIVE_CREATIVES", service="LineItemService", field_path="id"
                    )
        statuses = {"PauseLineItems": "PAUSED", "ResumeLineItems": "READY", "ArchiveLineItems": "PAUSED"}
        if operation not in statuses:
            raise NotImplementedError(f"unmodeled GAM line-item action {operation}")
        for item in held:
            item["status"] = statuses[operation]
            if operation == "ArchiveLineItems":
                item["isArchived"] = True
        return SoapObject(numChanges=len(held))

    services: dict[str, MagicMock] = {
        "LineItemService": MagicMock(
            getLineItemsByStatement=MagicMock(side_effect=_read_lines),
            performLineItemAction=MagicMock(side_effect=_line_item_action),
            updateLineItems=MagicMock(side_effect=_update_line_items),
        ),
        "OrderService": MagicMock(
            performOrderAction=MagicMock(side_effect=_order_action),
            getOrdersByStatement=MagicMock(
                side_effect=lambda statement: _page(_held_orders(), statement, fields=_PQL_FIELDS["order"])
            ),
        ),
        "NetworkService": MagicMock(
            getCurrentNetwork=MagicMock(
                return_value=current_network,
                side_effect=None if network_fault is None else gam_fault(network_fault),
            ),
            getAllNetworks=MagicMock(
                return_value=[deepcopy(current_network)] if reference_profile else list(all_networks)
            ),
        ),
        "UserService": MagicMock(
            getCurrentUser=MagicMock(
                return_value=_current_user(current_user_id, profile.user),
                side_effect=None
                if current_user_fault is None
                else gam_fault(current_user_fault, service="UserService"),
            )
        ),
        "CustomTargetingService": MagicMock(),
    }
    for service, method in GAM_CREATE_METHODS:
        setattr(services.setdefault(service, MagicMock()), method, MagicMock(side_effect=_creates(service, method)))

    custom = "CustomTargetingService"
    seeded_values = [
        SoapObject(id=value_id, customTargetingKeyId=key_id, name=name)
        for (key_id, name), value_id in (custom_targeting_values or {}).items()
    ]

    def custom_read(method: str, statement: Mapping[str, object]) -> SoapObject:
        query = str(statement.get("query") or "")
        if "\\'" in query:
            # Actual production literal failed on selectedv202608 (0a6422aa).
            raise gam_fault("PublisherQueryLanguageSyntaxError.UNPARSABLE", service=custom)
        held = created.get((custom, method), [])
        if method == "createCustomTargetingValues":
            held = [*seeded_values, *held]
        return _page(held, statement, fields=_PQL_FIELDS[method])

    def custom_action(
        method: str, expected_action: str, action: Mapping[str, object], statement: Mapping[str, object]
    ) -> SoapObject:
        if action["xsi_type"] != expected_action:
            raise NotImplementedError(f"unmodeled custom-targeting action {action['xsi_type']}")
        held = _matching(created.get((custom, method), []), statement, fields=_PQL_FIELDS[method])
        for item in held:
            item["status"] = "INACTIVE"
        return SoapObject(numChanges=len(held))

    for subject in ("Keys", "Values"):
        create = "createCustomTargeting" + subject
        setattr(services[custom], create, MagicMock(side_effect=_creates(custom, create)))
        # Bind the loop value, never a later iteration's method name.
        setattr(
            services[custom],
            "getCustomTargeting" + subject + "ByStatement",
            MagicMock(side_effect=lambda statement, method=create: custom_read(method, statement)),
        )
        setattr(
            services[custom],
            "performCustomTargeting" + ("Key" if subject == "Keys" else "Value") + "Action",
            MagicMock(
                side_effect=lambda action, statement, method=create, kind="DeleteCustomTargeting" + subject: (
                    custom_action(method, kind, action, statement)
                )
            ),
        )

    def _update_creatives(objects: list[Any], *_args: Any, **_kwargs: Any) -> list[SoapObject]:
        if client.creative_update_fault is not None:
            raise gam_fault(client.creative_update_fault, service="CreativeService")
        held = created.setdefault(("CreativeService", "createCreatives"), [])
        by_id = {str(item["id"]): item for item in held}
        replacements = [SoapObject(deepcopy(obj)) for obj in objects]
        for image in replacements:
            if (
                image.get("xsi_type") in {"ImageRedirectCreative", "ThirdPartyCreative", "Html5Creative"}
                and "size" in image
            ):
                _creative_fields(image)
                previous = by_id.get(str(image["id"]))
                if (
                    image["xsi_type"] == "ImageRedirectCreative"
                    and previous is not None
                    and _image_content(previous) == _image_content(image)
                ):
                    image["lastModifiedDateTime"] = previous["lastModifiedDateTime"]
            else:
                image["lastModifiedDateTime"] = format_datetime_for_gam(clock(), network_time_zone)
        return _update_held(
            held,
            replacements,
            immutable=("size",),
            service="CreativeService",
        )

    services["CreativeService"].updateCreatives = MagicMock(side_effect=_update_creatives)

    def _read_creatives(statement: Mapping[str, object]) -> SoapObject:
        page = _page(created.get(("CreativeService", "createCreatives"), []), statement, fields=_PQL_FIELDS["creative"])
        for creative in page["results"]:
            if creative.get("xsi_type") == "Html5Creative" and creative.get("html5Asset", {}).get("size"):
                asset_size = creative["html5Asset"]["size"]
                creative["overrideSize"] = _size_signature(creative["size"]) != _size_signature(asset_size)
        return page

    services["CreativeService"].getCreativesByStatement = MagicMock(side_effect=_read_creatives)
    lica = "LineItemCreativeAssociationService"
    _associate = _creates(lica, "createLineItemCreativeAssociations")

    def _associate_unless_refused(objects: list[Any], *args: Any, **kwargs: Any) -> list[SoapObject]:
        keys = ("lineItemId", "creativeId")
        held = {_entity_key(item, keys) for item in created.get((lica, "createLineItemCreativeAssociations"), [])}
        sent: set[tuple[str, ...]] = set()
        for index, obj in enumerate(objects):
            reason = client.refused_line_items.get(str(obj["lineItemId"]))
            if reason is not None:
                raise gam_fault(reason, service=lica)
            key = _entity_key(obj, keys)
            if key in held:
                raise gam_fault("CommonError.ALREADY_EXISTS", service=lica, field_path=f"[{index}].creativeId")
            if key in sent:
                raise NotImplementedError("no observed rule for duplicate pairs within one create batch")
            sent.add(key)
        return _associate(objects, *args, **kwargs)

    services[lica].createLineItemCreativeAssociations = MagicMock(side_effect=_associate_unless_refused)

    def _update_associations(objects: list[Mapping[str, object]]) -> list[SoapObject]:
        replacements = [SoapObject(deepcopy(obj)) for obj in objects]
        for association in replacements:
            _association_fields(association)
        return _update_held(
            created.get((lica, "createLineItemCreativeAssociations"), []),
            replacements,
            readonly=("status", "stats"),
            service=lica,
            key_fields=("lineItemId", "creativeId"),
        )

    services[lica].updateLineItemCreativeAssociations = MagicMock(side_effect=_update_associations)

    _serving = {"ActivateLineItemCreativeAssociations": "ACTIVE", "DeactivateLineItemCreativeAssociations": "INACTIVE"}

    def _association_action(action: Mapping[str, Any], statement: Mapping[str, Any], *_a: Any, **_k: Any) -> SoapObject:
        if action["xsi_type"] not in _serving:
            raise NotImplementedError(f"unmodeled GAM association action {action['xsi_type']}")
        held = _matching(
            created.get((lica, "createLineItemCreativeAssociations"), []), statement, fields=_PQL_FIELDS["association"]
        )
        for association in held:
            if association["status"] != _serving[action["xsi_type"]]:
                association["status"] = _serving[action["xsi_type"]]
                _association_fields(association)
        return SoapObject(numChanges=len(held))

    services[lica].performLineItemCreativeAssociationAction = MagicMock(side_effect=_association_action)
    services[lica].getLineItemCreativeAssociationsByStatement = MagicMock(
        side_effect=lambda statement: _page(
            created.get((lica, "createLineItemCreativeAssociations"), []), statement, fields=_PQL_FIELDS["association"]
        )
    )

    services["ReportService"] = MagicMock()
    services = {name: validated_service(name, mock) for name, mock in services.items()}

    def get_service(name: str, version: str = selected_version(), server: str | None = None) -> MagicMock:
        if version != selected_version():
            raise ValueError(f"GAM version {version} differs from selected version {selected_version()}")
        if name not in MODELED_OPERATIONS:
            raise NotImplementedError(f"GAM stand-in does not support service {name}")
        if server not in (None, ad_manager.DEFAULT_ENDPOINT):
            raise NotImplementedError(f"GAM stand-in does not support server {server}")
        return services[name]

    client.GetService.side_effect = get_service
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
    jobs: dict[str, SoapObject] = {}
    job_ids = itertools.count(8000001)

    def run(job: dict[str, object]) -> SoapObject:
        response = SoapObject(id=next(job_ids), reportQuery=deepcopy(job["reportQuery"]))
        jobs[str(response["id"])] = response
        return deepcopy(response)

    def status(job_id: object) -> str:
        if str(job_id) not in jobs:
            raise NotImplementedError("report job has no configured stand-in answer")
        return job_status

    def download(job_id: object, export_format: str) -> str:
        status(job_id)
        if export_format != "CSV_DUMP":
            raise NotImplementedError(f"stand-in report body is CSV_DUMP, not {export_format}")
        return download_url

    report_service.runReportJob.side_effect = run
    report_service.getReportJobStatus.side_effect = status
    report_service.getReportDownloadURL.side_effect = download
    client.report_jobs = jobs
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
    123456 and numeric trafficker ``123``; a test passes only what it needs to differ.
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
        "trafficker_id": "123",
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
