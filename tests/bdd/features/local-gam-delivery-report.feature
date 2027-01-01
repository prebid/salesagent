# Hand-authored feature — not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# What it grades: a buyer's get_media_buy_delivery for a buy a Google Ad Manager seller
# booked, while GAM has not finished reporting the period. AdCP 3.2.7
# get_media_buy_delivery.mdx line 19: "If delivery data for a buy is genuinely unavailable
# (e.g., the ad server has not yet reported a flight), the seller returns the buy in
# `media_buy_deliveries` with zero or partial metrics; the seller does not omit it". Line 148
# and line 659 scope `reporting_delayed` to webhook context, and
# get-media-buy-delivery-response.json defines `expected_availability` as "only present when
# status is reporting_delayed", so a buyer's pull carries the buy's lifecycle status and no
# `expected_availability`. The same schema's `errors` holds "reporting platform issues", so a
# report job GAM fails is an `errors[]` entry for that buy.
#
# The delivery_reporting storyboard's get_delivery step ("media_buy_deliveries array with at
# least one entry") runs against the Mock adapter, so the storyboard runner never reaches a
# GAM seller. These scenarios grade that obligation for a GAM seller, with the real
# GoogleAdManager adapter and only Google's SOAP client and report download stood in. The
# buyer observes the outcome on the get_media_buy_delivery response.
#
# Transports: a2a, mcp and rest. On e2e the tenant
# sells on the GAM network the environment configures, and each GAM Then reads it back
# (tests/harness/gam_network.py); a Given the configured network cannot be made into
# declares that with its own reason (GamSellerMixin).
#
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/get_media_buy_delivery.mdx
# @source repo=adcp ref=v3.2.14 path=dist/compliance/3.2.14/protocols/media-buy/scenarios/delivery_reporting.yaml pointer=/phases/simulate_and_verify
Feature: get_media_buy_delivery reports a Google Ad Manager buy while GAM has not finalised the period (local)

  # The requests name no dates, so their window ends now: a period GAM has not finalised.

  @T-UC-004-local-gam-unfinished-period @extension
  Scenario: A buy GAM is still reporting is returned with the figures GAM has so far
    Given the seller reports delivery from Google Ad Manager, which has reported 1200 impressions and 4.80 spend so far for the buyer's advertiser "3000001"
    And a media buy "mb-001" owned by "buyer-001" with status "active"
    And the seller booked "mb-001" as Google Ad Manager order "5000001"
    When the Buyer Agent requests delivery metrics for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buy_delivery spec
    And the response should include "mb-001" with 1200 impressions and 4.8 spend
    And the response should include the media buy status "active"
    And the media_buy_deliveries entry for "mb-001" omits the "expected_availability" field
    And the response should not include an error for "mb-001"

  @T-UC-004-local-gam-nothing-reported @extension
  Scenario: A buy GAM has not reported yet is returned with zero delivery
    Given the seller reports delivery from Google Ad Manager, which has reported nothing yet for the buyer's advertiser "3000001"
    And a media buy "mb-001" owned by "buyer-001" with status "active"
    And the seller booked "mb-001" as Google Ad Manager order "5000001"
    When the Buyer Agent requests delivery metrics for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buy_delivery spec
    And the response should include "mb-001" with zero impressions and zero spend
    And the response should not include an error for "mb-001"

  @T-UC-004-local-gam-own-order @extension
  Scenario: Each buy is reported with its own order's delivery, not its advertiser's
    Given the seller reports delivery from Google Ad Manager, which has reported these orders for the buyer's advertiser "3000001":
      | order   | impressions | spend |
      | 5000001 | 1000        | 4.00  |
      | 5000002 | 2000        | 8.00  |
      | 5000003 | 9000        | 36.00 |
    And a media buy "mb-001" owned by "buyer-001" with status "active"
    And the seller booked "mb-001" as Google Ad Manager order "5000001"
    And a media buy "5000002" owned by "buyer-001" with status "active"
    When the Buyer Agent requests delivery metrics for media_buy_ids ["mb-001", "5000002"]
    Then the response is compliant with the get_media_buy_delivery spec
    And the response should include "mb-001" with 1000 impressions and 4 spend
    And the response should include "5000002" with 2000 impressions and 8 spend

  @T-UC-004-local-gam-requested-dates @extension
  Scenario Outline: A buy is reported for the dates the buyer asked for, with the end date left out
    Given the seller reports delivery from Google Ad Manager, which has reported these orders for the buyer's advertiser "3000001":
      | order   | date       | impressions | spend |
      | 5000001 | 2026-02-28 | 100         | 0.40  |
      | 5000001 | 2026-03-01 | 1000        | 4.00  |
      | 5000001 | 2026-03-02 | 2000        | 8.00  |
      | 5000001 | 2026-07-01 | 9000        | 36.00 |
    And a media buy "mb-001" owned by "buyer-001" with status "active"
    And the seller booked "mb-001" as Google Ad Manager order "5000001"
    When the Buyer Agent requests delivery metrics with media_buy_ids=["mb-001"] start_date=<start> end_date=<end>
    Then the response is compliant with the get_media_buy_delivery spec
    And the response should include "mb-001" with <impressions> impressions and <spend> spend

    Examples:
      | start      | end        | impressions | spend |
      | 2026-03-01 | 2026-03-02 | 1000        | 4     |
      | 2026-02-28 | 2026-03-03 | 3100        | 12.4  |
      | 2026-02-01 | 2026-07-01 | 3100        | 12.4  |

  @T-UC-004-local-gam-no-order @extension
  Scenario: A buy with no Google Ad Manager order is reported with zero delivery
    Given the seller reports delivery from Google Ad Manager, which has reported these orders for the buyer's advertiser "3000001":
      | order   | impressions | spend |
      | 5000003 | 9000        | 36.00 |
    And a media buy "mb-001" owned by "buyer-001" with status "active"
    And a media buy "mb-002" owned by "buyer-001" with status "active"
    And the seller booked "mb-002" as Google Ad Manager order "gam_order_1a2b3c4d"
    When the Buyer Agent requests delivery metrics for media_buy_ids ["mb-001", "mb-002"]
    Then the response is compliant with the get_media_buy_delivery spec
    And the response should include "mb-001" with zero impressions and zero spend
    And the response should include "mb-002" with zero impressions and zero spend
    And the response should not include an error for "mb-001"

  @T-UC-004-local-gam-order-unknown @extension
  Scenario: A booked buy whose order is not recorded is a reporting platform issue for that buy
    Given the seller reports delivery from Google Ad Manager, which has reported these orders for the buyer's advertiser "3000001":
      | order   | impressions | spend |
      | 5000003 | 9000        | 36.00 |
    And a media buy "mb-001" owned by "buyer-001" with status "active"
    And the seller booked "mb-001" as line item "6000001", with no order recorded
    When the Buyer Agent requests delivery metrics for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buy_delivery spec
    And the response errors include code "SERVICE_UNAVAILABLE" for media buy "mb-001"

  @T-UC-004-local-gam-report-failed @extension
  Scenario: A GAM report job that fails is a reporting platform issue for that buy
    Given the seller reports delivery from Google Ad Manager, which fails the report job for the buyer's advertiser "3000001"
    And a media buy "mb-001" owned by "buyer-001" with status "active"
    And the seller booked "mb-001" as Google Ad Manager order "5000001"
    When the Buyer Agent requests delivery metrics for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buy_delivery spec
    And the response errors include code "SERVICE_UNAVAILABLE" for media buy "mb-001"
    # Whether the buy is also returned in media_buy_deliveries with zero metrics (line 19) is #2404.
