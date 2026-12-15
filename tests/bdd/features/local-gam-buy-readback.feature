# Hand-authored feature — not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# What it grades: get_media_buy_delivery for a buy a Google Ad Manager seller just created.
# AdCP 3.2.7 media-buy/get-media-buy-delivery-response.json: `by_package[].package_id` is the
# "Seller's package identifier", the one create_media_buy returned in `packages[].package_id`;
# `by_package[].rate` is, for fixed-rate pricing, "the agreed currency-denominated unit rate".
# pricing-options/cpm-option.json: `pricing_option_id` is "Unique identifier for this pricing
# option within the product", so two products may each have an option with the same id at
# different rates. A GAM package's delivery is its line item's: GAM's report rows carry the line
# item id.
#
# The delivery_reporting storyboard's get_delivery step checks the response schema, the
# presence of `media_buy_deliveries` and `totals.spend`, and that `by_package[*].package_id`
# contains both packages the create returned (DR-0001). It runs against the Mock adapter and
# reads no package's figures, and no storyboard reads `by_package[].rate`. These scenarios grade
# the ids and the figures for a GAM seller, with the real GoogleAdManager adapter and only
# Google's SOAP client and report download stood in. The buyer observes the outcome on the
# get_media_buy_delivery response.
#
# Transports: a2a, mcp and rest. On e2e the tenant
# sells on the GAM network the environment configures, and each GAM Then reads it back
# (tests/harness/gam_network.py); a Given the configured network cannot be made into
# declares that with its own reason (GamSellerMixin).
#
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/media-buy/get-media-buy-delivery-response.json
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/pricing-options/cpm-option.json pointer=/properties/pricing_option_id
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/get_media_buy_delivery.mdx
# @source repo=adcp ref=v3.2.7 path=dist/compliance/3.2.7/protocols/media-buy/scenarios/delivery_reporting.yaml pointer=/phases/simulate_and_verify
Feature: get_media_buy_delivery reports each package of a Google Ad Manager buy as created (local)

  Background:
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller's non-guaranteed products have pricing options:
      | product_id  | pricing_option_id | pricing_model | fixed_price | floor_price |
      | leaderboard | cpm_usd_fixed     | cpm           | 10.00       |             |
      | rectangle   | cpm_usd_fixed     | cpm           | 12.00       |             |
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the buyer's packages, over a 30-day flight, are:
      | product_id  | pricing_option_id | budget | bid_price |
      | leaderboard | cpm_usd_fixed     | 500    |           |
      | rectangle   | cpm_usd_fixed     | 600    |           |
    And the buyer already has another active media buy with this seller
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed

  @T-UC-004-local-gam-readback-each-package @extension
  Scenario: Each package is reported under its own id, with its line item's delivery, at its product's rate
    Given Google Ad Manager reports 1000 impressions and 10.00 spend for the "leaderboard" package's line item, and 3000 impressions and 36.00 spend for the "rectangle" package's line item
    When the Buyer Agent requests delivery for the media buy it just created
    Then the delivery report covers only the media buy it just created, with exactly these packages under the ids create_media_buy returned:
      | package     | impressions | spend | pricing_model | rate  | currency |
      | leaderboard | 1000        | 10.00 | cpm           | 10.00 | USD      |
      | rectangle   | 3000        | 36.00 | cpm           | 12.00 | USD      |

  @T-UC-004-local-gam-readback-unreported-package @extension
  Scenario: A package whose line item GAM has not reported is reported with zero delivery
    Given Google Ad Manager reports 1000 impressions and 10.00 spend for the "leaderboard" package's line item, and nothing for the "rectangle" package's line item
    When the Buyer Agent requests delivery for the media buy it just created
    Then the delivery report covers only the media buy it just created, with exactly these packages under the ids create_media_buy returned:
      | package     | impressions | spend | pricing_model | rate  | currency |
      | leaderboard | 1000        | 10.00 | cpm           | 10.00 | USD      |
      | rectangle   | 0           | 0.00  | cpm           | 12.00 | USD      |

  # get_media_buys with snapshots reads a GAM package's snapshot by the line item the package was
  # booked as. GAM's snapshot comes from the seller's cache of its line items' stats, which the
  # background orders sync keeps (GAMLineItem), not from a call to the network: the package's
  # line item id is what selects the cached stats, so a wrong id reads none.
  # get-media-buys-response.json (v3.2.7): a package's snapshot carries impressions.
  @T-UC-019-local-gam-snapshot-line-item @extension
  Scenario: A GAM package's snapshot reports the impressions synced for its own line item
    Given the buyer holds a buy booked in Google Ad Manager as order "8100001" in status "active" whose package "pkg-live" is line item "9100001" accepting 300x250
    And the seller's last sync of Google Ad Manager line item "9100001" recorded 4200 impressions
    When the Buyer Agent requests the buyer's booked media buy with its package snapshots
    Then package "pkg-live" of the booked media buy carries a snapshot of 4200 impressions
