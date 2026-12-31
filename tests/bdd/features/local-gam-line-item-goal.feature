# Hand-authored feature — not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# What it grades: the type, priority and goal of each line item a Google Ad Manager seller
# books for a buyer's create_media_buy, on the create path and on the seller's approval.
#
# AdCP 3.2.7 create_media_buy.mdx, Package Object: every package carries its own
# `pricing_option_id` ("Pricing option ID from product's `pricing_options` array") and its own
# `budget` ("Hard lifetime package spend cap in the media-buy currency"), and an auction package
# its bid, in `bidding` or the deprecated `bid_price` ("During 3.2, sellers accept either
# canonical `bidding` or one legacy representation on an effective package").
# pricing-models.mdx: CPM is the "Cost per 1,000 impressions", and "Budgets are always
# denominated at the `fixed_price` level ... that €10,000 is the buyer's cost". So a per-unit
# package's volume is its own budget at its selected option's unit price, and a flat-rate
# package is a "Fixed cost for the entire campaign period regardless of delivery volume".
#
# Google Ad Manager API (LineItem.priority, Goal.goalType, Goal.units): a line item books its
# type's default priority (SPONSORSHIP 4; STANDARD 8; NETWORK, BULK and PRICE_PRIORITY 12;
# HOUSE 16), each inside the range GAM accepts for the type. STANDARD and BULK take a
# LIFETIME goal; SPONSORSHIP, NETWORK and HOUSE take a DAILY goal whose units are a
# percentage of impressions; PRICE_PRIORITY takes LIFETIME, DAILY or NONE. The goal is in the
# unit the package is sold in (Goal.unitType): IMPRESSIONS for CPM, VIEWABLE_IMPRESSIONS for
# vCPM. The line item is billed at the selected option's unit price (LineItem.costType and
# costPerUnit); a flat-rate price is billed per day (CPD) over the flight's days.
#
# The sales-non-guaranteed storyboard's create_media_buy step sends two packages with different
# budgets and checks the response schema, `packages[0].package_id`, `media_buy_status` and
# `upstream_traffic`. The sales-guaranteed storyboard's step sends one package and grades the
# submitted task. Neither reads a line item's type, priority or goal, so these scenarios grade
# the booking in-process: the real GoogleAdManager adapter runs, and only Google's SOAP client
# is stood in.
#
# Transports: a2a, mcp and rest. On e2e the tenant
# sells on the GAM network the environment configures, and each GAM Then reads it back
# (tests/harness/gam_network.py); a Given the configured network cannot be made into
# declares that with its own reason (GamSellerMixin).
#
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/create_media_buy.mdx
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/advanced-topics/pricing-models.mdx
# @source repo=adcp ref=v3.2.14 path=dist/compliance/3.2.14/specialisms/sales-non-guaranteed/index.yaml pointer=/phases/create_buy
# @source repo=adcp ref=v3.2.14 path=dist/compliance/3.2.14/specialisms/sales-guaranteed/index.yaml pointer=/phases/create_buy_submitted
Feature: A Google Ad Manager seller books each package's own volume, type, priority and goal (local)

  @T-UC-002-local-gam-goal-per-package @extension
  Scenario: Each package's line item books that package's budget at the price of the option it selected
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller's guaranteed products have pricing options:
      | product_id | pricing_option_id | pricing_model | fixed_price | floor_price |
      | prod_a     | cpm_usd_standard  | cpm           | 12.00       |             |
      | prod_a     | cpm_usd_premium   | cpm           | 20.00       |             |
      | prod_b     | cpm_usd_standard  | cpm           | 12.00       |             |
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the buyer's packages, over a 14-day flight, are:
      | product_id | pricing_option_id | budget | bid_price |
      | prod_a     | cpm_usd_premium   | 600    |           |
      | prod_b     | cpm_usd_standard  | 420    |           |
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    # Match each package's recorded line item; GAM readback order is not request order.
    And Google Ad Manager holds each package's line item, under the line item id the package recorded:
      | lineItemType | priority | costType | costPerUnitMicros | goalType | unitType    | units |
      | STANDARD     | 8        | CPM      | 20000000          | LIFETIME | IMPRESSIONS | 30000 |
      | STANDARD     | 8        | CPM      | 12000000          | LIFETIME | IMPRESSIONS | 35000 |

  @T-UC-002-local-gam-goal-approved @extension
  Scenario: A buy the seller approves books each package's budget at the price of the option it selected
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller's guaranteed products have pricing options:
      | product_id | pricing_option_id | pricing_model | fixed_price | floor_price |
      | prod_a     | cpm_usd_standard  | cpm           | 12.00       |             |
      | prod_a     | cpm_usd_premium   | cpm           | 20.00       |             |
      | prod_b     | cpm_usd_standard  | cpm           | 12.00       |             |
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the seller names GAM line items "slot-{package_index}"
    And the tenant requires manual approval
    And the buyer's packages, over a 14-day flight, are:
      | product_id | pricing_option_id | budget | bid_price |
      | prod_a     | cpm_usd_premium   | 600    |           |
      | prod_b     | cpm_usd_standard  | 420    |           |
    When the Buyer Agent sends the create_media_buy request
    Then the response status should be "submitted"
    Given the pending buy's package rows are stored in reverse request order
    When the seller approves the media buy
    Then the seller's approval books the media buy
    And each package's recorded GAM line item is named for its original request position
    And Google Ad Manager holds each package's line item, under the line item id the package recorded:
      | lineItemType | priority | costType | costPerUnitMicros | goalType | unitType    | units |
      | STANDARD     | 8        | CPM      | 20000000          | LIFETIME | IMPRESSIONS | 30000 |
      | STANDARD     | 8        | CPM      | 12000000          | LIFETIME | IMPRESSIONS | 35000 |

  # #2645 is this seller's package-order obligation; AdCP fixes no vendor object order.
  # The buyer requests prod_b before prod_a. Its stored rows are reinserted with prod_a first.
  @T-UC-002-local-gam-goal-approved-order @extension
  Scenario: approval books the original package order when storage order differs
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller's guaranteed products have pricing options:
      | product_id | pricing_option_id | pricing_model | fixed_price | floor_price |
      | prod_a     | cpm_usd_standard  | cpm           | 12.00       |             |
      | prod_a     | cpm_usd_premium   | cpm           | 20.00       |             |
      | prod_b     | cpm_usd_standard  | cpm           | 12.00       |             |
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the tenant requires manual approval
    And the buyer's packages, over a 14-day flight, are:
      | product_id | pricing_option_id | budget | bid_price |
      | prod_b     | cpm_usd_standard  | 420    |           |
      | prod_a     | cpm_usd_premium   | 600    |           |
    And the seller names GAM line items "slot-{package_index}"
    When the Buyer Agent sends the create_media_buy request
    Then the response status should be "submitted"
    Given the pending buy's package rows are stored in reverse request order
    When the seller approves the media buy
    Then the seller's approval books the media buy
    And each package's recorded GAM line item is named for its original request position

  @T-UC-002-local-gam-approval-no-pricing-info @extension
  Scenario: The seller's approval books nothing for a package stored without the pricing option it selected
    # A package row stored before pending buys kept their pricing_info says nothing about
    # the option the package selected, so its volume cannot be planned; the approval does
    # not fall back to the product's first option.
    Given the account exists and is active
    And the seller's guaranteed product has pricing options:
      | product_id | pricing_option_id | pricing_model | fixed_price | floor_price |
      | prod_a     | cpm_usd_standard  | cpm           | 12.00       |             |
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And a media buy awaits the seller's approval with one package on the product, stored without its pricing_info
    When the seller approves the media buy
    Then the seller's approval fails on the package's missing pricing_info, and the media buy still awaits approval
    And Google Ad Manager received no order and no line item

  @T-UC-002-local-gam-goal-price-priority @extension
  Scenario Outline: A price-priority line item's goal units follow the goal type the product configures
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller's non-guaranteed product has pricing options:
      | product_id | pricing_option_id | pricing_model | fixed_price | floor_price |
      | prod_a     | cpm_usd_auction   | cpm           |             | 1.00        |
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001", with product settings '{"primary_goal_type": "<configured>"}'
    And the buyer's packages, over a 14-day flight, are:
      | product_id | pricing_option_id | budget   | bid_price |
      | prod_a     | cpm_usd_auction   | <budget> | <bid>     |
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    And Google Ad Manager received these line items, in package order:
      | lineItemType   | priority | costType | costPerUnitMicros | goalType   | unitType    | units   |
      | PRICE_PRIORITY | 12       | CPM      | <micros>          | <goalType> | IMPRESSIONS | <units> |

    # The line item is billed at the package's bid, not at the option's 1.00 floor.
    # 425 at 12.00 buys 35416.67 impressions: the volume is floored, so it never costs more
    # than the budget, and a DAILY goal floors the spread over 14 days (2529.76).
    # WEEKLY is not a goal type GAM accepts on PRICE_PRIORITY, so the type's LIFETIME goal is booked.
    # A NONE goal has no units: GAM stores -1 for it, whatever was sent (read back on the network in
    # run f1df24a0 on v202602; the v202608 reference leaves units under NONE unspecified).
    Examples:
      | configured | budget | bid   | micros   | goalType | units  |
      | LIFETIME   | 560    | 4.00  | 4000000  | LIFETIME | 140000 |
      | DAILY      | 560    | 4.00  | 4000000  | DAILY    | 10000  |
      | NONE       | 425    | 12.00 | 12000000 | NONE     | -1     |
      | DAILY      | 425    | 12.00 | 12000000 | DAILY    | 2529   |
      | WEEKLY     | 560    | 4.00  | 4000000  | LIFETIME | 140000 |

  @T-UC-002-local-gam-type-priority @extension
  Scenario Outline: A per-unit package books its type's default priority, and a share-of-voice type only for flat rate
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller's <delivery> product has pricing options:
      | product_id | pricing_option_id | pricing_model | fixed_price | floor_price |
      | prod_a     | <option>          | <model>       | 12.00       |             |
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001", with product settings '<settings>'
    And the buyer's packages, over a 14-day flight, are:
      | product_id | pricing_option_id | budget | bid_price |
      | prod_a     | <option>          | 420    |           |
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    And Google Ad Manager received these line items, in package order:
      | lineItemType | priority   | costType   | costPerUnitMicros | goalType   | unitType   | units |
      | <type>       | <priority> | <costType> | 12000000          | <goalType> | <unitType> | <units> |

    # A NONE goal has no units, which GAM stores as -1 (see the outline above).
    Examples:
      | delivery       | option            | model | settings                          | type           | priority | costType | goalType | unitType             | units |
      | guaranteed     | cpm_usd_standard  | cpm   | {}                                | STANDARD       | 8        | CPM      | LIFETIME | IMPRESSIONS          | 35000 |
      | guaranteed     | cpm_usd_standard  | cpm   | {"primary_goal_type": "DAILY"}    | STANDARD       | 8        | CPM      | LIFETIME | IMPRESSIONS          | 35000 |
      | guaranteed     | cpm_usd_standard  | cpm   | {"line_item_type": "NETWORK"}     | STANDARD       | 8        | CPM      | LIFETIME | IMPRESSIONS          | 35000 |
      | guaranteed     | cpm_usd_standard  | cpm   | {"line_item_type": "SPONSORSHIP"} | STANDARD       | 8        | CPM      | LIFETIME | IMPRESSIONS          | 35000 |
      | guaranteed     | cpm_usd_standard  | cpm   | {"line_item_type": "HOUSE"}       | STANDARD       | 8        | CPM      | LIFETIME | IMPRESSIONS          | 35000 |
      | guaranteed     | cpm_usd_standard  | cpm   | {"line_item_type": "BULK"}        | BULK           | 12       | CPM      | LIFETIME | IMPRESSIONS          | 35000 |
      | guaranteed     | vcpm_usd_standard | vcpm  | {}                                | STANDARD       | 8        | VCPM     | LIFETIME | VIEWABLE_IMPRESSIONS | 35000 |
      | non-guaranteed | cpm_usd_standard  | cpm   | {"line_item_type": "NETWORK"}     | PRICE_PRIORITY | 12       | CPM      | NONE     | IMPRESSIONS          | -1    |

  @T-UC-002-local-gam-type-flat-rate @extension
  Scenario Outline: A flat-rate package books the product's configured type when that type can sell it at a fixed price
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller's guaranteed product has pricing options:
      | product_id | pricing_option_id         | pricing_model | fixed_price | floor_price |
      | prod_a     | flat_rate_usd_sponsorship | flat_rate     | 7000.00     |             |
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001", with product settings '<settings>'
    And the buyer's packages, over a 14-day flight, are:
      | product_id | pricing_option_id         | budget | bid_price |
      | prod_a     | flat_rate_usd_sponsorship | 7000   |           |
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    And Google Ad Manager received these line items, in package order:
      | lineItemType | priority   | costType | costPerUnitMicros | goalType | unitType    | units |
      | <type>       | <priority> | CPD      | 500000000         | DAILY    | IMPRESSIONS | 100   |

    # The 7000.00 flat price over the 14-day flight is billed at 500.00 a day.
    Examples:
      | settings                       | type        | priority |
      | {"line_item_type": "STANDARD"} | SPONSORSHIP | 4        |
      | {"line_item_type": "NETWORK"}  | NETWORK     | 12       |
