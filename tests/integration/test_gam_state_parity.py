"""Exercise owned state parity below the buyer transport, through actual SDK and stand-in pages."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from zeep.xsd.valueobjects import CompoundValue

from src.adapters.gam.utils.formatters import format_datetime_for_gam
from tests.harness.gam_network import GamRead
from tests.helpers.gam_contract import GamContract
from tests.helpers.gam_parity import assert_held_state, assert_operation_outcome
from tests.helpers.gam_replay import EntityKind, EntityRef, IdentityFact, ReplayIdentities, build_correspondence
from tests.integration._gam_capture_helpers import _codec_exchange, _reply

pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]


def _draft_order(fields, identifier, *, creator, start, end, modified) -> dict[str, Any]:
    return {
        **fields,
        "id": identifier,
        "status": "DRAFT",
        "startDateTime": start,
        "endDateTime": end,
        "unlimitedEndDateTime": False,
        "lastModifiedDateTime": modified,
        "lastModifiedByApp": "Prebid S",
        "creatorId": creator,
        "currencyCode": "USD",
        "externalOrderId": 0,
        "isArchived": False,
        "isProgrammatic": False,
        "totalBudget": {"currencyCode": "USD", "microAmount": 0},
        "totalClicksDelivered": 0,
        "totalImpressionsDelivered": 0,
    }


@pytest.mark.parametrize("drift", ["none", "notes", "wrong-second", "wrong-zone", "missing", "extra"])
def test_held_orders_are_matched_by_identity_and_compared_in_full(local_origin_tls, tmp_path: Path, drift: str) -> None:
    service, operation = "OrderService", "getOrdersByStatement"
    statement = {"query": "WHERE name LIKE 'state-%' ORDER BY id ASC LIMIT 500 OFFSET 0"}
    # The server and stand-in assign different IDs and return different row orders.
    # Their independently authored order names identify them in both inventories.
    names = ("state-first", "state-second")
    # Both independent fixtures know the clock for these two empty-order creates.
    target = GamContract(live=False, clock=lambda: datetime(2026, 5, 1, 16, 5, 2, tzinfo=UTC))
    zone = "America/Los_Angeles"
    modified = {"date": {"year": 2026, "month": 5, "day": 1}, "hour": 9, "minute": 5, "second": 2, "timeZoneId": zone}
    start = {**modified, "hour": 10, "minute": 0, "second": 0}
    end = {**start, "date": {"year": 2027, "month": 5, "day": 1}}
    live_facts, target_facts, rows = [], [], []
    for index, name in enumerate(names):
        fields = {"name": name, "notes": f"note {index}", "advertiserId": 7, "traffickerId": 8}
        created = target.create(service, "createOrders", fields)
        target_facts.append(IdentityFact(EntityRef(EntityKind.ORDER, created["id"]), {"name": name}))
        identifier = 802 - index
        live_facts.append(IdentityFact(EntityRef(EntityKind.ORDER, identifier), {"name": name}))
        rows.append(_draft_order(fields, identifier, creator=18, start=start, end=end, modified=modified))
    # The differ may only map declared identifiers. External fixture IDs are the same in both runs.
    fixture_facts = [
        IdentityFact(EntityRef(kind, identifier), {"role": role})
        for kind, identifier, role in [(EntityKind.ADVERTISER, 7, "buyer"), (EntityKind.USER, 8, "trafficker")]
    ]
    creator_role = {"role": "current-user"}
    live_facts.append(IdentityFact(EntityRef(EntityKind.USER, 18), creator_role))
    target_facts.append(IdentityFact(EntityRef(EntityKind.USER, int(target.trafficker_id)), creator_role))
    mapping = build_correspondence(live_facts + fixture_facts, target_facts + fixture_facts)
    if drift == "notes":
        rows[0]["notes"] = "changed outside the buyer assertion"
    elif drift == "wrong-second":
        rows[0]["lastModifiedDateTime"] = {**modified, "second": 3}
    elif drift == "wrong-zone":
        rows[0]["lastModifiedDateTime"] = {**modified, "timeZoneId": "UTC"}
    elif drift == "missing":
        rows.pop(0)
    elif drift == "extra":
        rows.append({**rows[0], "id": 803, "name": "state-orphan"})
    rows.sort(key=lambda row: row["id"])  # This is the peer's declared ORDER BY.
    captured = _codec_exchange(
        local_origin_tls,
        tmp_path,
        service,
        operation,
        [statement],
        {"totalResultSetSize": len(rows), "startIndex": 0, "results": rows},
    )
    actual = GamRead(service, operation, statement, target.call(service, operation, statement))
    if drift == "none":
        assert_held_state("post", [captured], [actual], mapping)
        return
    with pytest.raises(AssertionError) as failure:
        assert_held_state("post", [captured], [actual], mapping)
    message = str(failure.value)
    assert all(text in message for text in ("post", service, operation, "order"))
    if drift == "notes":
        assert all(text in message for text in ("notes", "note 0", "changed outside the buyer assertion"))
    elif drift == "wrong-second":
        assert "lastModifiedDateTime" in message and "second" in message
    elif drift == "wrong-zone":
        assert "lastModifiedDateTime" in message and "timeZoneId" in message


@pytest.mark.parametrize("drift", ["none", "missing", "duplicate", "other-line", "changed-status"])
def test_held_association_grades_the_line_creative_pair_and_serving_fields(local_origin_tls, tmp_path, drift):
    service, operation = "LineItemCreativeAssociationService", "getLineItemCreativeAssociationsByStatement"
    statement = {"query": "ORDER BY lineItemId ASC, creativeId ASC LIMIT 500 OFFSET 0"}

    def facts(line_id, creative_id):
        line, creative = EntityRef(EntityKind.LINE_ITEM, line_id), EntityRef(EntityKind.CREATIVE, creative_id)
        return [
            IdentityFact(line, {"externalId": "left"}),
            IdentityFact(creative, {"name": "banner"}),
            IdentityFact(
                EntityRef(EntityKind.ASSOCIATION, (line_id, creative_id)),
                {},
                {"lineItemId": line, "creativeId": creative},
            ),
        ]

    def page(rows):
        return {"totalResultSetSize": len(rows), "startIndex": 0, "results": rows}

    native = {"lineItemId": 11, "creativeId": 24, "status": "ACTIVE"}
    capture = _codec_exchange(local_origin_tls, tmp_path, service, operation, [statement], page([native]))
    mapping = build_correspondence(facts(11, 24), facts(51, 74))
    row = {"lineItemId": 51, "creativeId": 74, "status": "ACTIVE"}
    rows = {
        "none": [row],
        "missing": [],
        "duplicate": [row, row],
        "other-line": [{**row, "lineItemId": 52}],
        "changed-status": [{**row, "status": "INACTIVE"}],
    }[drift]
    read = GamRead(service, operation, statement, page(rows))
    if drift == "none":
        assert_held_state("post", [capture], [read], mapping)
        return
    with pytest.raises(AssertionError) as failure:
        assert_held_state("post", [capture], [read], mapping)
    message = str(failure.value)
    details = {
        "missing": ("(11, 24)", "<absent>"),
        "duplicate": ("duplicate", "(51, 74)"),
        "other-line": ("(11, 24)", "(52, 74)"),
        "changed-status": ("(11, 24)", "status", "ACTIVE", "INACTIVE"),
    }
    assert all(text in message for text in (service, operation, "association", *details[drift]))


@pytest.mark.parametrize("drift", ["none", "changed-count", "lost-size", "changed-ratio"])
def test_line_placeholder_reply_retains_all_fields_after_matching_sizes(local_origin_tls, tmp_path, drift):
    service, operation = "LineItemService", "getLineItemsByStatement"
    first = {"size": {"width": 300, "height": 250, "isAspectRatio": False}, "expectedCreativeCount": 2}
    second = {"size": {"width": 728, "height": 90, "isAspectRatio": False}, "expectedCreativeCount": 1}
    native = {"results": [{"creativePlaceholders": [second, first]}]}
    capture = _codec_exchange(local_origin_tls, tmp_path, service, operation, [{"query": ""}], native)
    if drift == "changed-count":
        first["expectedCreativeCount"] = 1
    elif drift == "changed-ratio":
        second["size"]["isAspectRatio"] = True
    sizes = [first] if drift == "lost-size" else [first, second]
    replay = {"results": [{"creativePlaceholders": sizes}]}
    mapping = build_correspondence([], [])
    if drift == "none":
        assert_operation_outcome(capture, replay, mapping)
    else:
        with pytest.raises(AssertionError, match="creativePlaceholders"):
            assert_operation_outcome(capture, replay, mapping)


@pytest.mark.parametrize(
    "drift",
    ["none", "replaced-url", "replaced-id", "changed-size", "wrong-host", "foreign-network", "foreign-advertiser"],
)
def test_html5_read_compares_the_asset_issued_for_that_creative(local_origin_tls, tmp_path, drift):
    from tests.helpers.gam_replay import CorrespondenceError, _asset_url_parents
    from tests.helpers.gam_wsdl import _service_schema, selected_version

    service, operation = "CreativeService", "getCreativesByStatement"
    proxy, _ = _service_schema(service, selected_version())
    html_type = proxy.zeep_client.get_type(f"{{{proxy._GetBindingNamespace()}}}Html5Creative")
    native_url = "//s0.2mdn.net/dfp/123/456/789/index.html"
    replay_url = "//s0.2mdn.net/dfp/321/654/987/index.html"
    capture = _codec_exchange(
        local_origin_tls,
        tmp_path,
        service,
        operation,
        [{"query": ""}],
        {"results": [html_type(id=12, html5Asset={"assetId": 15, "assetUrl": native_url, "fileSize": 2922})]},
    )

    def facts(creative, asset, url, network, advertiser):
        parent = EntityRef(EntityKind.CREATIVE, creative)
        url_parents = {"creative": parent, **_asset_url_parents(url, advertiser)}
        return [
            IdentityFact(EntityRef(EntityKind.NETWORK, network), {"role": "current-network"}),
            IdentityFact(EntityRef(EntityKind.ADVERTISER, advertiser), {"role": "advertiser"}),
            IdentityFact(parent, {"name": "upload"}),
            IdentityFact(EntityRef(EntityKind.ASSET, asset), {"field": "assetId"}, {"creative": parent}),
            IdentityFact(EntityRef(EntityKind.ASSET_URL, url), {"field": "assetUrl"}, url_parents),
        ]

    live_facts = facts(12, 15, native_url, 123, 456)
    if drift in {"foreign-network", "foreign-advertiser"}:
        foreign = replay_url.replace("321" if drift == "foreign-network" else "654", "111")
        with pytest.raises(CorrespondenceError, match="asset-url|assetUrl"):
            build_correspondence(live_facts, facts(21, 51, foreign, 321, 654))
        return
    mapping = build_correspondence(live_facts, facts(21, 51, replay_url, 321, 654))
    asset = {"assetId": 51, "assetUrl": replay_url, "fileSize": 2922}
    if drift == "replaced-url":
        asset["assetUrl"] = replay_url.replace("987", "988")
    elif drift == "replaced-id":
        asset["assetId"] = 52
    elif drift == "wrong-host":
        asset["assetUrl"] = replay_url.replace("s0.2mdn.net", "other.invalid")
    elif drift == "changed-size":
        asset["fileSize"] = 2923
    target = {"results": [{"xsi_type": "Html5Creative", "id": 21, "html5Asset": asset}]}
    if drift == "none":
        assert_operation_outcome(capture, target, mapping)
    else:
        with pytest.raises((AssertionError, CorrespondenceError), match="html5Asset"):
            assert_operation_outcome(capture, target, mapping)


@pytest.mark.parametrize("variant", ["unordered", "ordered", "partial", "changed-field", "duplicate"])
def test_only_the_complete_unordered_booking_line_page_matches_rows_by_identity(local_origin_tls, tmp_path, variant):
    service, operation = "LineItemService", "getLineItemsByStatement"
    where = "WHERE orderId = :orderId"
    order = " ORDER BY id ASC" if variant == "ordered" else ""
    statement = {
        "query": f"{where}{order} LIMIT 500 OFFSET 0",
        "values": [{"key": "orderId", "value": {"xsi_type": "NumberValue", "value": "77"}}],
    }
    observed = [{"id": 80, "name": "first", "priority": 8}, {"id": 90, "name": "second", "priority": 10}]
    replayed = [{**observed[1], "id": 21}, {**observed[0], "id": 34}]
    mapping = build_correspondence(
        [IdentityFact(EntityRef(EntityKind.LINE_ITEM, row["id"]), {"name": row["name"]}) for row in observed],
        [IdentityFact(EntityRef(EntityKind.LINE_ITEM, row["id"]), {"name": row["name"]}) for row in replayed],
    )
    if variant == "changed-field":
        replayed[0]["priority"] = 9
    elif variant == "duplicate":
        replayed[0] = replayed[1]
    page = {"totalResultSetSize": 3 if variant == "partial" else 2, "startIndex": 0}
    captured = _codec_exchange(
        local_origin_tls, tmp_path, service, operation, [statement], {**page, "results": observed}
    )
    if variant == "unordered":
        assert_operation_outcome(captured, {**page, "results": replayed}, mapping)
    else:
        with pytest.raises(AssertionError, match="priority" if variant == "changed-field" else "results"):
            assert_operation_outcome(captured, {**page, "results": replayed}, mapping)


@pytest.mark.parametrize("drift", ["none", "outside-write", "changed-on-read"])
def test_booking_clock_uses_the_captured_write_window_and_remembers_it_on_read(local_origin_tls, tmp_path, drift):
    from tests.helpers.gam_parity import assert_booking_parity

    service, create, read = "OrderService", "createOrders", "getOrdersByStatement"
    zone = "America/Los_Angeles"
    start = format_datetime_for_gam(datetime(2028, 1, 15, tzinfo=UTC), zone)
    end = format_datetime_for_gam(datetime(2028, 2, 15, tzinfo=UTC), zone)
    fields = {
        "name": "clock-order",
        "advertiserId": 7,
        "traffickerId": 8,
        "startDateTime": start,
        "endDateTime": end,
    }
    held: dict[str, Any] = {}

    def book() -> None:
        if local_origin_tls.last_request.method == "POST":
            now = datetime.now(UTC)
            if drift == "outside-write":
                now -= timedelta(days=1)
            held.update(
                _draft_order(fields, 804, creator=8, start=start, end=end, modified=format_datetime_for_gam(now, zone))
            )
            body = _reply(0, service=service, operation=create, value=[held])
            local_origin_tls.respond_with(body=body, content_type="text/xml")

    # The origin stamps the order after receiving the actual TLS POST. The
    # capture writer independently measures the request and response boundaries.
    local_origin_tls.on_request = book
    creation = _codec_exchange(local_origin_tls, tmp_path / "create", service, create, [[fields]], [])
    local_origin_tls.reset()
    if drift == "changed-on-read":
        held["lastModifiedDateTime"] = start
    statement = {"query": "WHERE id = 804"}
    page = {"totalResultSetSize": 1, "startIndex": 0, "results": [held]}
    observed = _codec_exchange(local_origin_tls, tmp_path / "read", service, read, [statement], page)
    target = GamContract(live=False)

    def roles(advertiser: int, user: int) -> tuple[IdentityFact, ...]:
        return (
            IdentityFact(EntityRef(EntityKind.ADVERTISER, advertiser), {"fixture": "buyer"}),
            IdentityFact(EntityRef(EntityKind.USER, user), {"role": "current-user"}),
        )

    identities = ReplayIdentities(roles(7, 8), roles(int(target.advertiser_id), int(target.trafficker_id)))
    if drift == "none":
        assert_booking_parity([creation], [observed], identities, profile=None, prefix="clock-")
    else:
        with pytest.raises(AssertionError, match="lastModifiedDateTime"):
            assert_booking_parity([creation], [observed], identities, profile=None, prefix="clock-")


@pytest.mark.parametrize("difference", ["token", "width", "path", "destination", "duplicate-token"])
def test_only_the_issued_creative_preview_token_may_vary(local_origin_tls, tmp_path: Path, difference: str) -> None:
    service, operation = "CreativeService", "createCreatives"
    base = "https://partner.googleadservices.com/gampad/ads?gct="
    rest = "&iu=234&gdfp_req=1&height=250&width=300&impl=ifr&sfv=1-0-46"
    payload = {
        "xsi_type": "ImageRedirectCreative",
        "name": "preview-control",
        "advertiserId": 7,
        "size": {"width": 300, "height": 250},
        "imageUrl": "https://prebid.org/creative.png",
        "destinationUrl": "https://prebid.org/?gct=buyer-content",
    }
    from tests.helpers.gam_wsdl import _service_schema, selected_version

    proxy, _ = _service_schema(service, selected_version())
    image = proxy.zeep_client.get_type(f"{{{proxy._GetBindingNamespace()}}}ImageRedirectCreative")
    observed = image(
        **{key: value for key, value in payload.items() if key != "xsi_type"},
        id=41,
        previewUrl=base + "issued-by-the-test-origin" + rest,
    )
    reply = {**payload, "id": 41, "previewUrl": base + "issued-by-the-stand-in" + rest}
    if difference == "width":
        reply["previewUrl"] = str(reply["previewUrl"]).replace("width=300", "width=301")
    elif difference == "path":
        reply["previewUrl"] = str(reply["previewUrl"]).replace("gampad/ads", "gampad/other")
    elif difference == "destination":
        reply["destinationUrl"] = "https://prebid.org/?gct=different-buyer-content"
    elif difference == "duplicate-token":
        reply["previewUrl"] = str(reply["previewUrl"]) + "&gct=extra"
    op = _codec_exchange(local_origin_tls, tmp_path, service, operation, [[payload]], [observed])
    roles = [
        IdentityFact(EntityRef(EntityKind.CREATIVE, 41), {"name": "preview-control"}),
        IdentityFact(EntityRef(EntityKind.ADVERTISER, 7), {"fixture": "buyer"}),
    ]
    mapping = build_correspondence(roles, roles)
    if difference == "token":
        assert_operation_outcome(op, [reply], mapping)
    else:
        with pytest.raises(AssertionError, match="destinationUrl" if difference == "destination" else "previewUrl"):
            assert_operation_outcome(op, [reply], mapping)


@pytest.mark.parametrize("peer_count", [1, 0], ids=["matches", "different-action-count"])
def test_reply_grades_the_actual_number_of_orders_approved(local_origin_tls, tmp_path: Path, peer_count: int) -> None:
    service, operation = "OrderService", "performOrderAction"
    target = GamContract(live=False)
    order = target.order()
    action = {"xsi_type": "ApproveAndOverbookOrders"}
    statement = {"query": f"WHERE id = {order['id']}"}
    result = target.call(service, operation, action, statement)
    capture = _codec_exchange(
        local_origin_tls, tmp_path, service, operation, [action, statement], {"numChanges": peer_count}
    )
    correspondence = build_correspondence([], [])
    if peer_count == 1:
        assert_operation_outcome(capture, result, correspondence)
    else:
        with pytest.raises(AssertionError) as failure:
            assert_operation_outcome(capture, result, correspondence)
        assert all(term in str(failure.value) for term in (service, operation, "numChanges", "expected 0, actual 1"))


def test_current_user_compares_the_stand_in_value_with_native_soap(local_origin_tls, tmp_path: Path) -> None:
    service, operation = "UserService", "getCurrentUser"
    target = GamContract(live=False)
    user = target.call(service, operation)
    assert isinstance(user, CompoundValue)
    assert user["id"] == user.id and not hasattr(user, "get")
    # The independently configured peer has the same user profile under a different user ID.
    live_id = 131
    profile = {
        "id": live_id,
        "name": "Stand-in trafficker",
        "email": "trafficker@example.invalid",
        "roleId": 3100009,
        "roleName": "Administrator",
        "isActive": True,
        "isServiceAccount": False,
    }
    capture = _codec_exchange(local_origin_tls, tmp_path, service, operation, [], profile)
    role = {"role": "current-user"}
    mapping = build_correspondence(
        [IdentityFact(EntityRef(EntityKind.USER, live_id), role)],
        [IdentityFact(EntityRef(EntityKind.USER, user.id), role)],
    )
    assert_operation_outcome(capture, user, mapping)
    user["name"] = "different trafficker"
    with pytest.raises(AssertionError, match="different trafficker"):
        assert_operation_outcome(capture, user, mapping)
