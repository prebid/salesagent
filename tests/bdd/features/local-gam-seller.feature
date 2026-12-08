# Hand-authored feature — not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# What it grades: the objects a Google Ad Manager seller sends its ad server when a buyer's
# create_media_buy succeeds. AdCP 3.2.7 create_media_buy.mdx requires a seller to return
# synchronous success with a seller-issued media_buy_id when every product is
# non_guaranteed. The sales-non-guaranteed storyboard's create_media_buy step carries the
# `upstream_traffic` check ("a real non-guaranteed buy creates line items / orders /
# campaigns in the seller's adserver"), which this repo's storyboard runner cannot observe
# from the buyer's wire (docs/test-obligations/storyboard-wireability.yaml). These
# scenarios are the in-process grading of that check for a GAM seller: the real
# GoogleAdManager adapter runs, and only Google's SOAP client is stood in. A buy booked at
# create and held for a creative under review (enums/media-buy-status.json,
# pending_creatives: "the seller has already accepted the buy") is not booked again when the
# seller approves that creative.
#
# A seller whose GAM configuration names no trafficker books the order as the GAM user it signs
# in as (UserService.getCurrentUser). When GAM refuses to name that user, the buyer reads the
# code the seller's GAM fault classification assigns, never a missing-configuration error.
# AdCP 3.2.7 transport-errors.mdx Rule 1: "Translate upstream errors into AdCP error codes ...
# An HTTP 429 from a seller's internal API becomes `RATE_LIMITED`." enums/error-code.json:
# RATE_LIMITED is "Request rate exceeded ... Recovery: transient". GAM holds no order or line
# item for the refused buy.
#
# Transports: a2a, mcp and rest. On e2e the tenant
# sells on the GAM network the environment configures, and each GAM Then reads it back
# (tests/harness/gam_network.py); a Given the configured network cannot be made into
# declares that with its own reason (GamSellerMixin).
#
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/create_media_buy.mdx
# @source repo=adcp ref=v3.2.7 path=dist/compliance/3.2.7/specialisms/sales-non-guaranteed/index.yaml pointer=/phases/create_buy
# @source repo=adcp ref=v3.2.7 path=docs/building/operating/transport-errors.mdx
# @source repo=adcp ref=v3.2.7 path=static/schemas/source/enums/error-code.json
Feature: A Google Ad Manager seller books the buyer's media buy in Google Ad Manager (local)

  @T-UC-002-local-gam-order @extension
  Scenario: A non-guaranteed buy is booked as a GAM order for the buyer's advertiser, with a line item on the product's ad unit
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    And the buyer holds a media buy booked in Google Ad Manager as one order, for advertiser "3000001", trafficked by "2000001"
    And Google Ad Manager received one line item, in that order, targeting ad unit "4000001" with its descendants

  @T-UC-002-local-gam-trafficker-signed-in-user @extension
  Scenario: A seller that set no trafficker books the order as the GAM user it signs in as
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager with no trafficker set on ad unit "4000001", and the buyer is its advertiser "3000001", on a network where it signs in as GAM user "2000002"
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    And the buyer holds a media buy booked in Google Ad Manager as one order, for advertiser "3000001", trafficked by "2000002"

  @T-UC-002-local-gam-trafficker-lookup-refused @extension
  Scenario: A seller that set no trafficker, whose network refuses to name its user for quota, books nothing, and the buyer reads RATE_LIMITED
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager with no trafficker set on ad unit "4000001", and the buyer is its advertiser "3000001", on a network that refuses to name the user it signs in as with "QuotaError.EXCEEDED_QUOTA"
    When the Buyer Agent sends the create_media_buy request
    Then the response contains error code RATE_LIMITED
    And Google Ad Manager received no order and no line item

  # The synchronous success create_media_buy.mdx requires of a non-guaranteed buy is a booked
  # buy: the seller approves the order it created, and GAM holds it APPROVED (Order.status,
  # Ad Manager API v202602). Migrated from tests/e2e/test_gam_lifecycle.py, which graded the
  # adapter alone.
  @T-UC-002-local-gam-order-approved @extension
  Scenario: A non-guaranteed buy's GAM order is approved when the buy is created
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    And Google Ad Manager holds the order it created as approved

  # The buy is booked when it is created and held for the creative under review. The approved
  # creative is created in GAM and placed on the line item at create, once (#2378). Approving
  # the held creative uploads it to the same order and approves that order (#1690); the
  # creative placed at create is not uploaded again.
  @T-UC-002-local-gam-creatives-on-create @extension
  Scenario: Creatives named on create reach the booked line item, and approving the held one books no second order
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the package references the buyer's approved 300x250 image creative "cr-ready" showing "https://example.com/ready.png" and its creative "cr-held" showing "https://example.com/held.png" that awaits the seller's review
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    And Google Ad Manager created one image creative for advertiser "3000001" showing "https://example.com/ready.png"
    And Google Ad Manager associated each creative it created with the line item it created
    When the seller approves creative "cr-held"
    Then the buyer holds a media buy booked in Google Ad Manager as one order, for advertiser "3000001", trafficked by "2000001"
    And Google Ad Manager created image creatives for advertiser "3000001" showing "https://example.com/ready.png, https://example.com/held.png"
    And Google Ad Manager associated each creative it created with the line item it created
    And Google Ad Manager was asked to approve the order it created, on booking and on the creative's approval

  # A creative GAM holds from an earlier buy is placed on the new line item, not created
  # again. A re-sync with changed content puts such a creative back under review; it is then
  # held like any other. The seller's approval sends the approved content to the creative GAM
  # holds (CreativeService.updateCreatives) and places it. Approving one that is already on
  # the line item sends no second association.
  @T-UC-002-local-gam-held-creative-on-create @extension
  Scenario Outline: A creative GAM already holds is placed on the new line item once: at create when approved, else on its approval
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the package references the buyer's 300x250 image creative "cr-placed" showing "https://prebid.org/placed.png", <status> and already held by Google Ad Manager as creative "7000001"
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    And Google Ad Manager created no creative
    And Google Ad Manager associated <associated> with the line item it created
    When the seller approves creative "cr-placed"
    Then Google Ad Manager created no creative
    And Google Ad Manager associated creative "7000001" with the line item it created

    Examples:
      | status                       | associated         |
      | approved                     | creative "7000001" |
      | awaiting the seller's review | no creative        |

  # Declared seller extensions, ungraded by the upstream storyboard. The pinned
  # targeting.mdx Implementation Guidelines require rejecting unsupported targeting.
  # These preserve the rejection intent formerly in test_gam_supported_only.py;
  # automatic booking builds package targeting before it creates the GAM order.
  @T-UC-002-local-gam-unsupported-targeting @extension @error
  Scenario Outline: An automatic buy with unsupported targeting is refused before GAM books it - <case>
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the package targeting_overlay is <overlay>
    When the Buyer Agent sends the create_media_buy request
    Then the response contains error code UNSUPPORTED_FEATURE
    And the wire error details should include capability "<capability>"
    And the wire error details should include rejected_value "<value>"
    And Google Ad Manager received no order and no line item

    Examples:
      | case     | overlay                              | capability         | value  |
      | device   | {"device_type_any_of": ["mobile"]}   | device_type_any_of | mobile |
      | OS       | {"os_any_of": ["iOS"]}               | os_any_of          | iOS    |
      | keywords | {"keywords_any_of": ["sports"]}      | keywords_any_of    | sports |
