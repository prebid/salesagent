# Hand-authored feature — not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# What it grades: a package the buyer creates paused is paused in Google Ad Manager.
#
# AdCP 3.2.7 media-buy/package-request.json types the request's `paused`: "Whether this
# package should be created in a paused state. Paused packages do not deliver impressions.
# Defaults to false."
#
# Google Ad Manager marks LineItem.status read-only, so a status sent with a new line item is
# ignored, and it refuses a pause on a line item of an order that is not approved
# (LineItemOperationError.NOT_APPLICABLE, prebid/salesagent#2636 probe 1a). Both were observed
# on a GAM network on 2026-12-03: a package booked with `paused: true` gave a line item that was
# not paused, while the buyer read `paused: true`. The seller therefore pauses the line item
# with a line item action once the order is approved, on each path that approves it: the
# create itself, the seller's approval of a buy held for review, and the background approval
# job, which approves the order when GAM refuses the create's approval because its forecast is
# not ready (ForecastError.NO_FORECAST_YET). The seller starts that job once the buy is stored,
# so a refused pause fails a buy that exists. When GAM does not pause the line item, the seller
# archives the order (Order.isArchived) and the buy fails: a package created paused never
# serves.
#
# No storyboard reads the ad server, so these scenarios are ungraded by the storyboards. The
# real GoogleAdManager adapter runs, and only Google's SOAP client is stood in.
#
# Transports: a2a, mcp and rest. On e2e the tenant sells on the GAM network the environment
# configures and the order and line items are read back from it (tests/harness/gam_network.py);
# a row whose Given injects a GAM fault is declared unrealizable there with its own reason
# (GamSellerMixin).
#
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/media-buy/package-request.json pointer=/properties/paused
Feature: A package created paused is paused in Google Ad Manager (local)

  Background:
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller's guaranteed products have pricing options:
      | product_id | pricing_option_id | pricing_model | fixed_price | floor_price |
      | prod_a     | cpm_usd_standard  | cpm           | 12.00       |             |
      | prod_b     | cpm_usd_standard  | cpm           | 20.00       |             |
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"

  # Each row books the buy on one approval path, and GAM either takes the pause or refuses it.
  # A refused pause archives the order and fails the buy, which get_media_buys reports as
  # "rejected" (enums/media-buy-status.json: "Declined by the seller"); a create that the
  # refusal fails keeps no buy at all.
  @T-UC-002-local-gam-created-paused @extension
  Scenario Outline: The line item of a package created paused is paused once its order is approved - <path>, <hold>
    Given the tenant approval mode is <approval>
    And the buyer's packages, over a 14-day flight, are:
      | product_id | pricing_option_id | budget | bid_price |
      | prod_a     | cpm_usd_standard  | 600    |           |
      | prod_b     | cpm_usd_standard  | 420    |           |
    And the buyer asks for the first of those packages to be created paused
    And Google Ad Manager answers the order's first approval <first approval>
    And Google Ad Manager answers an action on a line item of an approved order <line item action>
    When the Buyer Agent sends the create_media_buy request, which the seller books <booked>
    Then <create answer>
    And <approval answer>
    And Google Ad Manager holds the order it created as <order>
    And Google Ad Manager holds the "prod_a" package's line item <prod_a line item>, and the "prod_b" package's line item not paused
    When the Buyer Agent lists its media buys of every status with get_media_buys
    Then <buy reading>

    Examples:
      | path            | hold    | approval      | first approval                       | line item action                             | booked                | create answer                                                                                       | approval answer                                             | order    | prod_a line item | buy reading                                                                                    |
      | in request      | held    | auto-approval | by approving it                      | by taking it                                 | at once               | the create answers "completed", reporting the "prod_a" package paused and the "prod_b" package not | no media buy awaits the seller's approval                   | approved | paused           | get_media_buys reports one buy whose "prod_a" package is paused and whose "prod_b" package is not             |
      | in request      | refused | auto-approval | by approving it                      | with "LineItemOperationError.NOT_APPLICABLE" | at once               | the error code should be "INVALID_STATE"                                                            | no media buy awaits the seller's approval                   | archived | not paused       | get_media_buys reports no media buy                                                            |
      | seller approval | held    | manual        | by approving it                      | by taking it                                 | on approving it       | the response status should be "submitted"                                                           | the seller's approval books the media buy                   | approved | paused           | get_media_buys reports one buy whose "prod_a" package is paused and whose "prod_b" package is not             |
      | seller approval | refused | manual        | by approving it                      | with "LineItemOperationError.NOT_APPLICABLE" | on approving it       | the response status should be "submitted"                                                           | the seller's approval fails with error code "INVALID_STATE" | archived | not paused       | get_media_buys reports one buy, "rejected", whose "prod_a" package is paused and whose "prod_b" package is not |
      | background job  | held    | auto-approval | with "ForecastError.NO_FORECAST_YET" | by taking it                                 | in its background job | the create answers "completed", reporting the "prod_a" package paused and the "prod_b" package not | no media buy awaits the seller's approval                   | approved | paused           | get_media_buys reports one buy whose "prod_a" package is paused and whose "prod_b" package is not             |
      | background job  | refused | auto-approval | with "ForecastError.NO_FORECAST_YET" | with "LineItemOperationError.NOT_APPLICABLE" | in its background job | the create answers "completed", reporting the "prod_a" package paused and the "prod_b" package not | no media buy awaits the seller's approval                   | archived | not paused       | get_media_buys reports one buy, "rejected", whose "prod_a" package is paused and whose "prod_b" package is not |
