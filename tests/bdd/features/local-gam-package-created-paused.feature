# Locally-added feature: a package the buyer creates paused is paused in Google Ad Manager.
#
# AdCP 3.2.7 media-buy/package-request.json types the request's `paused`: "Whether this
# package should be created in a paused state. Paused packages do not deliver impressions.
# Defaults to false."
#
# Google Ad Manager marks LineItem.status read-only, so a status sent with a new line item is
# ignored, and it refuses a pause on a line item of a draft order
# (LineItemOperationError.NOT_APPLICABLE). Both were observed on a GAM network on 2026-12-03:
# a package booked with `paused: true` gave a line item that was not paused, while the buyer
# read `paused: true`. The seller therefore pauses the line item with a line item action once
# the order is approved.
#
# The real GoogleAdManager adapter runs, with only Google's SOAP client stood in; the stand-in
# refuses a pause on a line item of an order that is not approved. No storyboard reads the ad
# server, so these scenarios are ungraded by the storyboards.
#
# Transports: a2a, mcp and rest. The live server has no stand-in GAM network, so the setup
# declares itself unrealizable on e2e (GamSellerMixin.sell_through_gam).
#
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/media-buy/package-request.json pointer=/properties/paused
Feature: A package created paused is paused in Google Ad Manager (local)

  Background:
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller's guaranteed products have pricing options:
      | product_id | pricing_option_id | pricing_model | fixed_price | floor_price |
      | prod_a     | cpm_usd_standard  | cpm           | 12.00       |             |
      | prod_b     | cpm_usd_standard  | cpm           | 12.00       |             |
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"

  @T-UC-002-local-gam-created-paused @extension
  Scenario: The line item of a package created paused is paused once the order is approved
    Given the buyer's packages, over a 14-day flight, are:
      | product_id | pricing_option_id | budget | bid_price |
      | prod_a     | cpm_usd_standard  | 600    |           |
      | prod_b     | cpm_usd_standard  | 420    |           |
    And the buyer asks for the first of those packages to be created paused
    When the Buyer Agent sends the create_media_buy request
    Then Google Ad Manager was sent no status with a new line item
    And Google Ad Manager holds the first line item paused and the second not paused

  @T-UC-002-local-gam-created-paused-after-approval @extension
  Scenario: The line item of a package created paused is paused when the seller approves the buy
    Given the tenant requires manual approval
    And the buyer's packages, over a 14-day flight, are:
      | product_id | pricing_option_id | budget | bid_price |
      | prod_a     | cpm_usd_standard  | 600    |           |
      | prod_b     | cpm_usd_standard  | 420    |           |
    And the buyer asks for the first of those packages to be created paused
    When the Buyer Agent sends the create_media_buy request
    Then the response status should be "submitted"
    When the seller approves the media buy
    Then Google Ad Manager was sent no status with a new line item
    And Google Ad Manager holds the first line item paused and the second not paused
