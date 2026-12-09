"""Removing a seed rule makes the actual shared case fail, without a second oracle."""

from pathlib import Path

import pytest
from googleads.errors import GoogleAdsServerFault

from tests.helpers.gam_client import gam_fault
from tests.helpers.gam_contract import CASES, LICA, UNRESOLVED_CLICK_URLS, GamContract


@pytest.mark.parametrize(
    "case_id",
    [
        "reserved-urls",
        "clickthrough",
        "none-goal",
        "association-sizes",
        "pause-resume",
        "resume-prerequisite",
        "snapshot-native-alias",
    ],
)
def test_shared_case_detects_missing_vendor_rule(case_id: str, tmp_path: Path) -> None:
    network = GamContract(live=False)
    assert network.client is not None
    if case_id in ("reserved-urls", "clickthrough"):
        # External stand-in defect: blindly echo the otherwise valid negative input.
        network.client.GetService("CreativeService").createCreatives.side_effect = lambda supplied: [
            {**supplied[0], "id": 1}
        ]
    elif case_id == "none-goal":
        method = network.client.GetService("LineItemService").createLineItems
        original = method.side_effect

        def unnormalized(supplied):
            answer = original(supplied)
            for item in [*answer, *network.client.created_objects[("LineItemService", "createLineItems")]]:
                item["primaryGoal"]["units"] = 35416
            return answer

        method.side_effect = unnormalized
    elif case_id == "association-sizes":
        method = network.client.GetService(LICA).getLineItemCreativeAssociationsByStatement
        original = method.side_effect

        def missing_sizes(statement):
            page = original(statement)
            for item in page["results"]:
                item.pop("sizes", None)
            return page

        method.side_effect = missing_sizes
    elif case_id == "resume-prerequisite":
        method = network.client.GetService("LineItemService").performLineItemAction
        original = method.side_effect

        def missing_active_guard(action: dict[str, object], statement: dict[str, object]) -> object:
            assert network.client is not None
            orders = network.client.created_objects[("OrderService", "createOrders")]
            if action["xsi_type"] == "ResumeLineItems" and any(order["status"] == "APPROVED" for order in orders):
                return {"numChanges": 1}
            return original(action, statement)

        method.side_effect = missing_active_guard
    elif case_id == "snapshot-native-alias":
        method = network.client.GetService("CreativeService").createCreatives
        original = method.side_effect

        def aliased_reply(supplied):
            assert network.client is not None
            original(supplied)
            return network.client.created_objects[("CreativeService", "createCreatives")]

        method.side_effect = aliased_reply
    else:
        network.client.GetService("LineItemService").performLineItemAction.side_effect = lambda *_args: {
            "numChanges": 1
        }
    selected = {"resume-prerequisite": "pause-resume", "snapshot-native-alias": "snapshot-create"}.get(case_id, case_id)
    case = next(case for case in CASES if case.id == selected)
    try:
        with pytest.raises(AssertionError):
            case.execute(network)
    finally:
        network.close(tmp_path / "defect.json")


@pytest.mark.parametrize("url", UNRESOLVED_CLICK_URLS)
def test_reserved_url_case_detects_refusal_of_an_accepted_host(url: str, tmp_path: Path) -> None:
    network = GamContract(live=False)
    assert network.client is not None
    create = network.client.GetService("CreativeService").createCreatives
    original = create.side_effect

    def reject_host(supplied):
        if supplied[0]["destinationUrl"] == url:
            raise gam_fault(
                "InvalidUrlError.INVALID_FORMAT", service="CreativeService", field_path="[0].destinationUrl"
            )
        return original(supplied)

    create.side_effect = reject_host
    case = next(case for case in CASES if case.id == "reserved-urls")
    try:
        with pytest.raises(GoogleAdsServerFault, match="InvalidUrlError.INVALID_FORMAT"):
            case.execute(network)
    finally:
        network.close(tmp_path / "defect.json")
