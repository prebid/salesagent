# Hand-authored feature — not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# What it grades: the terms get_media_buy_delivery prices each package of a buy at.
# AdCP 3.2.7 media-buy/get-media-buy-delivery-response.json: `by_package[].rate` is, for
# fixed-rate pricing, "the agreed currency-denominated unit rate".
# pricing-options/cpc-option.json: `pricing_option_id` is unique only within its product. So a
# package's clicks are priced at the rate agreed for that package: not at its own product's
# option as the seller has since repriced it, and not at another product's option that shares
# the id.
#
# A package stored without its terms has no agreed rate to report. The response schema
# requires `pricing_model`, `rate` and `currency` on every `by_package` entry, so the seller
# refuses the request with CONFIGURATION_ERROR, naming the package (#2130); it does not price
# the package from the catalog's option under its id. enums/error-code.json: "the buyer cannot
# fix it, retrying will not help, and reporting to the seller's operator is the only
# remediation", recovery terminal. L3/error-handling.mdx: "The catalog has no generic
# `INTERNAL_ERROR` code by design, and `CONFIGURATION_ERROR` is deliberately narrower — it
# covers the actionable slice where the remediation is "report this to the seller's operator.""
# The code's examples are deployment settings; the pin does not name a stored row, and this
# seller reads the row as the same defect, because only its operator can repair it.
# The refusal covers the whole request, in the raised lane. enums/error-code.json on this code:
# "The deployment cannot produce a success artifact, so sellers MUST flip transport-level failure
# markers", so it cannot travel as an advisory in `errors[]` beside the other buys' figures.
#
# Ungraded by storyboard: delivery_reporting's get_delivery step checks the response schema,
# `media_buy_deliveries`, `totals.spend` and the package ids in `by_package`, and no storyboard
# reads `by_package[].rate`.
#
# Transports: a2a, mcp, rest and e2e_rest.
#
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/media-buy/get-media-buy-delivery-response.json
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/pricing-options/cpc-option.json pointer=/properties/pricing_option_id
# @source repo=adcp ref=v3.2.7 path=docs/building/by-layer/L3/error-handling.mdx
# @source repo=adcp ref=v3.2.14 path=dist/compliance/3.2.14/protocols/media-buy/scenarios/delivery_reporting.yaml pointer=/phases/simulate_and_verify
Feature: get_media_buy_delivery prices each package at the terms agreed for it (local)

  @T-UC-004-local-unreported-package-cpc-own-rate @extension
  Scenario: A CPC package's clicks are priced at its own agreed rate, not at the catalog's current options under its id
    Given a media buy "mb-001" owned by "buyer-001" with status "active"
    And package "pkg_cpc" uses pricing_model "cpc" with rate 0.50 and currency "USD"
    And the seller's catalog now prices package "pkg_cpc"'s pricing_option_id at cpc rate 2.00, on the package's own product and on another product
    And the ad server adapter reports 1000 impressions and 10.00 spend for "pkg_cpc"
    When the Buyer Agent requests delivery metrics for media_buy_ids ["mb-001"]
    Then the delivery report for "mb-001" has exactly these packages:
      | package | impressions | spend | pricing_model | rate | clicks |
      | pkg_cpc | 1000        | 10.00 | cpc           | 0.50 | 20     |

  @T-UC-004-local-unreported-package-cpc-own-spend @extension
  Scenario: Each CPC package's clicks come from its own spend, not from the media buy's total
    Given a media buy "mb-001" owned by "buyer-001" with status "active"
    And the media buy carries exactly these fixed-price packages:
      | package  | pricing_model | rate | currency |
      | pkg_a    | cpc           | 2.00 | USD      |
      | pkg_b    | cpc           | 2.00 | USD      |
      | pkg_dime | cpc           | 0.10 | USD      |
      | pkg_idle | cpc           | 2.00 | USD      |
      | pkg_cpm  | cpm           | 5.00 | USD      |
    And the ad server adapter reports delivery for these packages:
      | package  | impressions | spend  |
      | pkg_a    | 10000       | 100.00 |
      | pkg_b    | 30000       | 300.00 |
      | pkg_dime | 1000        | 0.30   |
      | pkg_idle | 500         | 0.00   |
      | pkg_cpm  | 20000       | 100.00 |
    When the Buyer Agent requests delivery metrics for media_buy_ids ["mb-001"]
    Then the delivery report for "mb-001" has exactly these packages:
      | package  | impressions | spend  | pricing_model | rate | clicks |
      | pkg_a    | 10000       | 100.00 | cpc           | 2.00 | 50     |
      | pkg_b    | 30000       | 300.00 | cpc           | 2.00 | 150    |
      | pkg_dime | 1000        | 0.30   | cpc           | 0.10 | 3      |
      | pkg_idle | 500         | 0.00   | cpc           | 2.00 | 0      |
      | pkg_cpm  | 20000       | 100.00 | cpm           | 5.00 |        |

  @T-UC-004-local-unreported-package-incomplete-stored-terms @extension
  Scenario: A fixed-price package stored with terms that omit their rate is refused as the seller's store defect
    Given a media buy "mb-001" owned by "buyer-001" with status "active"
    And package "pkg_001" was stored with fixed-price terms that omit their rate
    And the ad server adapter reports 1000 impressions and 10.00 spend for "pkg_001"
    When the Buyer Agent requests delivery metrics for media_buy_ids ["mb-001"]
    Then the response contains error code CONFIGURATION_ERROR
    And the error recovery should be "terminal"
    And the wire error details should include package_id "pkg_001"

  @T-UC-004-local-unreported-package-no-stored-terms @extension
  Scenario: A package stored without its pricing terms is refused, not priced from the catalog's options under its id
    Given a media buy "mb-001" owned by "buyer-001" with status "active"
    And package "pkg_001" was stored without its pricing terms
    And the seller's catalog now prices package "pkg_001"'s pricing_option_id at cpm rate 2.00, on the package's own product and on another product
    And the ad server adapter reports 1000 impressions and 10.00 spend for "pkg_001"
    When the Buyer Agent requests delivery metrics for media_buy_ids ["mb-001"]
    Then the response contains error code CONFIGURATION_ERROR
    And the error recovery should be "terminal"
    And the wire error details should include package_id "pkg_001"
