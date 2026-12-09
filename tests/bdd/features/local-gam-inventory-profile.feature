# Hand-authored feature — not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# What it grades: a Google Ad Manager seller books a product whose inventory comes from an
# inventory profile, and its line item targets the profile's inventory (#2273, #2803). A product
# can also carry ProductInventoryMapping rows. The inventory profile wins over them, because the
# profile's inventory is what the product is sold with; the rows apply only to a product with no
# profile (#2802, ``Product.line_item_config``).
#
# AdCP 3.2.7 create_media_buy.mdx requires a seller to return synchronous success with a
# seller-issued media_buy_id when every product is non_guaranteed. Which ad server inventory a
# seller books a product on is the seller's own configuration: the pin names no inventory profile
# and no mapping row, so the inventory these scenarios read is graded against the seller's own
# rule, ungraded by any storyboard. The sales-non-guaranteed storyboard's create_media_buy step
# carries the `upstream_traffic` check, which this repo's storyboard runner cannot observe from
# the buyer's wire (docs/test-obligations/storyboard-wireability.yaml), so these scenarios grade
# the booking in-process: the real GoogleAdManager adapter runs, and only Google's SOAP client is
# stood in.
#
# Transports: a2a, mcp and rest. On e2e the tenant
# sells on the GAM network the environment configures, and each GAM Then reads it back
# (tests/harness/gam_network.py); a Given the configured network cannot be made into
# declares that with its own reason (GamSellerMixin). Each ad unit a scenario names is one of
# the network's configured ad units (GAM_SUITE_AD_UNIT_IDS), and no scenario names more than two.
# The configured network lists no placement, so a placement row declares that on e2e and runs
# on a2a, mcp and rest.
#
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/create_media_buy.mdx
# @source repo=adcp ref=v3.2.7 path=dist/compliance/3.2.7/specialisms/sales-non-guaranteed/index.yaml pointer=/phases/create_buy
Feature: A Google Ad Manager seller books a product on its inventory profile's inventory (local)

  # Every scenario runs on both booking paths: the create that books the buy at once, and the
  # seller's approval of a held buy (execute_approved_media_buy), which resolves the line item's
  # inventory through the same ProductRepository.line_item_config. And on both inventory kinds:
  # an ad unit (targetedAdUnits) and a placement (targetedPlacements).

  @T-UC-002-local-gam-inventory-profile @extension
  Scenario Outline: A product whose inventory comes from an inventory profile can be bought, on the profile's <kind>, when the seller books it <booked>
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the tenant approval mode is <approval>
    And the product's inventory comes from an inventory profile of <kind> "<profile_inventory>"
    When the Buyer Agent sends the create_media_buy request, which the seller books <booked>
    Then the response status should be "<status>"
    And Google Ad Manager received one line item, in that order, targeting ad units "<ad_units>" with their descendants and placements "<placements>"

    Examples:
      | kind      | profile_inventory | ad_units | placements | approval      | booked          | status    |
      | ad unit   | 4000002           | 4000002  |            | auto-approval | at once         | completed |
      | ad unit   | 4000002           | 4000002  |            | manual        | on approving it | submitted |
      | placement | 5000002           |          | 5000002    | auto-approval | at once         | completed |
      | placement | 5000002           |          | 5000002    | manual        | on approving it | submitted |

  # The product is mapped to the seller's own ad unit 4000001, so the mapping and the profile
  # name different inventory with two configured ad units: a booking on 4000001 means the
  # mapping won.
  @T-UC-002-local-gam-inventory-profile-wins @extension
  Scenario Outline: A product with both an inventory profile and a <kind> mapping is booked on the profile's <kind>, when the seller books it <booked>
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the tenant approval mode is <approval>
    And the product's inventory comes from an inventory profile of <kind> "<profile_inventory>"
    And the product is mapped to synced Google Ad Manager <kind> "<mapped_inventory>"
    When the Buyer Agent sends the create_media_buy request, which the seller books <booked>
    Then the response status should be "<status>"
    And Google Ad Manager received one line item, in that order, targeting ad units "<ad_units>" with their descendants and placements "<placements>"

    Examples:
      | kind      | profile_inventory | mapped_inventory | ad_units | placements | approval      | booked          | status    |
      | ad unit   | 4000002           | 4000001          | 4000002  |            | auto-approval | at once         | completed |
      | ad unit   | 4000002           | 4000001          | 4000002  |            | manual        | on approving it | submitted |
      | placement | 5000002           | 5000001          |          | 5000002    | auto-approval | at once         | completed |
      | placement | 5000002           | 5000001          |          | 5000002    | manual        | on approving it | submitted |

  # A mapping replaces the product's own ids of its kind only: a placement mapping leaves the
  # product's own ad unit 4000001 targeted, and adds the placement.
  @T-UC-002-local-gam-inventory-mappings @extension
  Scenario Outline: A product with no inventory profile is booked on the <kind> it is mapped to, when the seller books it <booked>
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the tenant approval mode is <approval>
    And the product is mapped to synced Google Ad Manager <kind> "<mapped_inventory>"
    When the Buyer Agent sends the create_media_buy request, which the seller books <booked>
    Then the response status should be "<status>"
    And Google Ad Manager received one line item, in that order, targeting ad units "<ad_units>" with their descendants and placements "<placements>"

    Examples:
      | kind      | mapped_inventory | ad_units | placements | approval      | booked          | status    |
      | ad unit   | 4000003          | 4000003  |            | auto-approval | at once         | completed |
      | ad unit   | 4000003          | 4000003  |            | manual        | on approving it | submitted |
      | placement | 5000003          | 4000001  | 5000003    | auto-approval | at once         | completed |
      | placement | 5000003          | 4000001  | 5000003    | manual        | on approving it | submitted |
