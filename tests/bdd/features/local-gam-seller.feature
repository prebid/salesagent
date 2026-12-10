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
# Network/user discovery belongs to onboarding. Booking consumes detached persisted
# connection facts: a missing trafficker is CONFIGURATION_ERROR and writes no order
# or line item. Actual rejected discovery, including quota, is graded at the admin
# onboarding endpoint in BR-ADMIN-OPERATOR-REFUSALS T-ADMIN-REFUSAL-044.
# Pinned compliance-error-codes.mdx assigns missing seller configuration to the
# operator (terminal), rather than asking a buyer to retry an undiscovered fact.
#
# It also grades the refusals the seller's own GAM product configuration causes before
# anything is written to GAM. A native_style_id or custom_targeting_keys GAM cannot take
# refuses the buy with CONFIGURATION_ERROR (compliance-error-codes.mdx), on a create and on
# the seller's approval of a held buy. A format family the product's settings exclude refuses
# it with UNSUPPORTED_FEATURE (enums/error-code.json), also when the buy names no creative.
#
# Transports: a2a, mcp and rest. On e2e the tenant
# sells on the GAM network the environment configures, and each GAM Then reads it back
# (tests/harness/gam_network.py); a Given the configured network cannot be made into
# declares that with its own reason (GamSellerMixin).
#
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/create_media_buy.mdx
# @source repo=adcp ref=v3.2.7 path=dist/compliance/3.2.7/specialisms/sales-non-guaranteed/index.yaml pointer=/phases/create_buy
# @source repo=adcp ref=v3.2.7 path=docs/snippets/compliance-error-codes.mdx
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
  Scenario: The signed-in GAM user persisted at onboarding traffics the booked order
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager with the signed-in user selected at onboarding on ad unit "4000001", and the buyer is its advertiser "3000001", on a network where it signs in as GAM user "2000002"
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    And the buyer holds a media buy booked in Google Ad Manager as one order, for advertiser "3000001", trafficked by "2000002"

  @T-UC-002-local-gam-trafficker-lookup-refused @extension
  Scenario: A seller missing its persisted trafficker refuses booking before vendor writes
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the seller has no persisted GAM "trafficker_id" setting
    When the Buyer Agent sends the create_media_buy request
    Then the response contains error code CONFIGURATION_ERROR
    And the response error field is trafficker_id
    And Google Ad Manager received no order and no line item

  # The synchronous success create_media_buy.mdx requires of a non-guaranteed buy is a booked
  # buy: the seller approves the order it created, and GAM holds it APPROVED (Order.status,
  # Ad Manager API v202608). Migrated from tests/e2e/test_gam_lifecycle.py, which graded the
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
    And Google Ad Manager holds the order it created as approved
    When the seller approves creative "cr-held"
    Then the buyer holds a media buy booked in Google Ad Manager as one order, for advertiser "3000001", trafficked by "2000001"
    And Google Ad Manager created image creatives for advertiser "3000001" showing "https://example.com/ready.png, https://example.com/held.png"
    And Google Ad Manager associated each creative it created with the line item it created
    And Google Ad Manager holds the order it created as approved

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

  # A placeholder typed NATIVE names a creative template: CreativePlaceholder.creativeTemplateId
  # is "only required if creativeSizeType is CreativeSizeType.NATIVE" (Ad Manager API v202602).
  # The seller books the product's native_style_id as that template, and the display slot
  # beside it names none. The product publishes both as canonical format options, and its GAM
  # configuration is generated from them.
  @T-UC-002-local-gam-native-template @extension
  Scenario: A native slot is booked with the product's native_style_id as its creative template, and the display slot with none
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001", with product formats '{"format_options": [{"format_kind": "image", "format_option_id": "display_300x250", "params": {"width": 300, "height": 250}}, {"format_kind": "native_in_feed", "format_option_id": "native_feed", "params": {}}]}', with native creative template "987654"
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    And Google Ad Manager received one line item, whose creative placeholders are:
      | size    | creativeSizeType | creativeTemplateId |
      | 300x250 | PIXEL            |                    |
      | 1x1     | NATIVE           | 987654             |

  # A format that names a GAM creative template of its own
  # (implementation_config.format_overrides, platform_config.gam.creative_placeholder) is booked
  # with that template. It states no size type, which GAM reads as PIXEL
  # (CreativePlaceholder.creativeSizeType, Ad Manager API v202602). The product's
  # native_style_id goes to the placeholders typed NATIVE, and this one is not, so it keeps
  # its own.
  @T-UC-002-local-gam-format-template-kept @extension
  Scenario: A format that names its own creative template is booked with it, not with the product's native_style_id
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001", with native creative template "987654", with format "display_300x250_image" on creative template "12345678"
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    And Google Ad Manager received one line item, whose creative placeholders are:
      | size | creativeSizeType | creativeTemplateId |
      | 1x1  | NATIVE           | 12345678           |

  # A creative template id is an integer (CreativePlaceholder.creativeTemplateId is xsd:long,
  # Ad Manager API v202602), so a native_style_id that is not one is the seller's
  # misconfiguration, which the buyer cannot fix: CONFIGURATION_ERROR, terminal, and the
  # operation fails (docs/snippets/compliance-error-codes.mdx § CONFIGURATION_ERROR @ 3.2.7,
  # "Wire placement"). error.field names the stored setting: core/error.json @ 3.2.7 defines
  # field as the "Field path associated with the error in JSONPath-lite format" and does not
  # say which document the path is in. The seller refuses before it writes anything to GAM.
  # Ungraded at 3.2.7: no storyboard under dist/compliance/3.2.7/ grades a seller emitting it.
  @T-UC-002-local-gam-native-template-refused @extension
  Scenario: A product whose native_style_id is not a GAM id refuses the buy, and nothing is written to GAM
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the stored GAM product settings contain '{"native_style_id": "abc"}'
    When the Buyer Agent sends the create_media_buy request
    Then the request is refused on the wire with code "CONFIGURATION_ERROR" recovery "terminal" naming field "native_style_id"
    And no media buy is persisted for the tenant
    And Google Ad Manager received no order and no line item

  # A valid plan is required for submission. If the stored document becomes unreadable
  # while the buy awaits approval, approval refuses it before execution and the seller
  # can retry once the configuration is repaired. The review rule is a local extension.
  @T-UC-002-local-gam-native-template-refused-on-approval @extension
  Scenario: A held buy on a product whose native_style_id is not a GAM id is refused at the seller's approval, and the buy still awaits approval
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the tenant requires manual approval
    When the Buyer Agent sends the create_media_buy request
    Then the response status should be "submitted"
    When the stored GAM product settings contain '{"native_style_id": "abc"}'
    And the seller approves the media buy
    Then the seller's approval fails with error code "CONFIGURATION_ERROR" naming field "native_style_id"
    And the media buy still awaits approval
    And Google Ad Manager received no order and no line item

  # AdCP create_media_buy, Error Handling, and compliance-error-codes.mdx (3.2.7)
  # classify these failures without requiring priority between them. RFC #2529 §3
  # requires a typed product before plan can judge the buyer's pricing selection.
  # The precedence when both inputs are invalid is a local extension, ungraded by the pin.
  @T-UC-002-local-gam-unreadable-product-before-pricing @extension
  Scenario: An unreadable GAM product is refused before its buyer's unsupported pricing option can be planned
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller's guaranteed products have pricing options:
      | product_id | pricing_option_id | pricing_model | fixed_price | floor_price |
      | prod_a     | cpcv_usd_fixed    | cpcv          | 0.05        |             |
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the stored GAM product settings contain '{"native_style_id": "abc"}'
    And the buyer's packages, over a 14-day flight, are:
      | product_id | pricing_option_id | budget | bid_price |
      | prod_a     | cpcv_usd_fixed    | 600    |           |
    When the Buyer Agent sends the create_media_buy request
    Then the request is refused on the wire with code "CONFIGURATION_ERROR" recovery "terminal" naming field "native_style_id"
    And no media buy is persisted for the tenant
    And Google Ad Manager received no order and no line item

  @T-UC-002-local-gam-unsupported-pricing @extension
  Scenario: A buy on a pricing model GAM does not sell identifies the buyer's pricing option
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller's guaranteed products have pricing options:
      | product_id | pricing_option_id | pricing_model | fixed_price | floor_price |
      | prod_a     | cpcv_usd_fixed    | cpcv          | 0.05        |             |
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the buyer's packages, over a 14-day flight, are:
      | product_id | pricing_option_id | budget | bid_price |
      | prod_a     | cpcv_usd_fixed    | 600    |           |
    When the Buyer Agent sends the create_media_buy request
    Then the operation should fail with error code "VALIDATION_ERROR"
    And the VALIDATION_ERROR refusal's problems are exactly:
      | field                         | code                |
      | packages[0].pricing_option_id | UNSUPPORTED_FEATURE |
    And no media buy is persisted for the tenant
    And Google Ad Manager received no order and no line item

  # custom_targeting_keys is read through the same model as native_style_id, so a stored value
  # that is none of its three formats is the same refusal at the same point: before booking,
  # naming the setting (the citations of @T-UC-002-local-gam-native-template-refused apply).
  @T-UC-002-local-gam-custom-targeting-refused @extension
  Scenario: A product whose custom_targeting_keys GAM cannot take refuses the buy, and nothing is written to GAM
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the stored GAM product settings contain '{"custom_targeting_keys": {"groups": "not-a-list"}}'
    When the Buyer Agent sends the create_media_buy request
    Then the request is refused on the wire with code "CONFIGURATION_ERROR" recovery "terminal" naming field "custom_targeting_keys"
    And no media buy is persisted for the tenant
    And Google Ad Manager received no order and no line item

  @T-UC-002-local-gam-custom-targeting-refused-on-approval @extension
  Scenario: A held buy on a product whose custom_targeting_keys GAM cannot take is refused at the seller's approval, and the buy still awaits approval
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the tenant requires manual approval
    When the Buyer Agent sends the create_media_buy request
    Then the response status should be "submitted"
    When the stored GAM product settings contain '{"custom_targeting_keys": {"groups": "not-a-list"}}'
    And the seller approves the media buy
    Then the seller's approval fails with error code "CONFIGURATION_ERROR" naming field "custom_targeting_keys"
    And the media buy still awaits approval
    And Google Ad Manager received no order and no line item

  # The pre-booking check computes every package's placeholders, also for a package that names
  # no creative, so what the placeholder computation refuses is refused before the order is
  # written. Here the product's GAM settings exclude the display family of the image option
  # the package selects: UNSUPPORTED_FEATURE, naming the kind and the families the product takes
  # (the citation of @T-UC-002-local-gam-family-excluded-on-approval applies). A buy that
  # named no creative used to reach this refusal in create_line_items, after create_order had
  # written the order.
  @T-UC-002-local-gam-family-excluded-no-creatives @extension
  Scenario: A buy with no creatives selecting a format option whose family the product's GAM settings exclude is refused, and nothing is written to GAM
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001", with product formats '{"format_options": [{"format_kind": "image", "format_option_id": "display_300x250", "params": {"width": 300, "height": 250}}]}', with product settings '{"supported_format_types": ["video"]}'
    And the package selects that format option by its format_option_ref
    When the Buyer Agent sends the create_media_buy request
    Then the operation should fail with error code "UNSUPPORTED_FEATURE"
    And the wire error UNSUPPORTED_FEATURE details rejected_value should be "image"
    And the wire error UNSUPPORTED_FEATURE details accepted_values should be ["video"]
    And no media buy is persisted for the tenant
    And Google Ad Manager received no order and no line item
