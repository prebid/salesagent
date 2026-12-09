"""Broadstreet campaign, advertisement and placement receipts on every buyer transport."""

from pytest_bdd import parsers, scenarios, then

scenarios("features/local-uc002-broadstreet-campaign-id.feature")


@then("Broadstreet receives only the campaign creation request")
def then_campaign_without_creative_writes(ctx: dict) -> None:
    assert [row["operation"] for row in ctx["env"].broadstreet_receipts()] == ["campaigns"]


@then(parsers.parse('Broadstreet receives a placement on campaign "{campaign}" after creating its advertisement'))
def then_placement_uses_campaign(ctx: dict, campaign: str) -> None:
    receipts = ctx["env"].broadstreet_receipts()
    assert [row["operation"] for row in receipts] == ["campaigns", "advertisements", f"campaigns/{campaign}/placements"]
    assert receipts[-1]["body"] == {"zone_id": "301", "advertisement_id": "601"}
