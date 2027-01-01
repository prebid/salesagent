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
# gam.Adapter adapter runs, and only Google's SOAP client is stood in. A buy booked at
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
# A refusal for the network's requests-per-second quota (QuotaError.EXCEEDED_QUOTA) is made
# again after a wait, as Google advises for that reason: "wait about 5 seconds and then retry
# the request ... If it fails again, try increasing the wait time" (QuotaError.Reason, Ad
# Manager API). The waits for one call have a budget; the stand-in's budget leaves room for
# exactly one retry, so a network that keeps refusing is asked twice. Any other QuotaError
# reason is not a per-second limit, and the seller answers it without asking again.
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
# @source repo=adcp ref=v3.2.14 path=dist/compliance/3.2.14/specialisms/sales-non-guaranteed/index.yaml pointer=/phases/create_buy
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
    And Google Ad Manager was asked twice for the user it signs in as

  # A stored key google-auth cannot build credentials from is the seller's configuration, as a
  # key that is not JSON is: CONFIGURATION_ERROR (compliance-error-codes.mdx), never an internal
  # error. ServiceAccount.for_key refuses such a key, so only a key stored before it checked keys
  # can be one; the settings fold copies a stored key as it is. GAM receives nothing.
  @T-UC-002-local-gam-malformed-service-account-key @extension
  Scenario: A seller whose stored service-account key Google cannot read books nothing, and the buyer reads CONFIGURATION_ERROR
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the seller's stored Google Ad Manager service-account key is '{}'
    When the Buyer Agent sends the create_media_buy request
    Then the response contains error code CONFIGURATION_ERROR
    And Google Ad Manager received no order and no line item

  @T-UC-002-local-gam-trafficker-lookup-quota-retried @extension
  Scenario: A seller whose network refuses to name its user for quota once asks again, and books the buy
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager with no trafficker set on ad unit "4000001", and the buyer is its advertiser "3000001", on a network that refuses to name the user it signs in as with "QuotaError.EXCEEDED_QUOTA" once
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    And the buyer holds a media buy booked in Google Ad Manager as one order, for advertiser "3000001", trafficked by "2000009"
    And Google Ad Manager was asked twice for the user it signs in as

  # REPORT_JOB_LIMIT counts a network's running report jobs; a wait of seconds does not clear
  # it. The stand-in refuses the user lookup with it only to state a QuotaError reason that
  # is not the per-second limit; nobody has seen GAM refuse getCurrentUser with it.
  @T-UC-002-local-gam-trafficker-lookup-other-quota @extension
  Scenario: A seller whose network refuses to name its user with a quota reason other than the per-second limit does not ask again
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager with no trafficker set on ad unit "4000001", and the buyer is its advertiser "3000001", on a network that refuses to name the user it signs in as with "QuotaError.REPORT_JOB_LIMIT"
    When the Buyer Agent sends the create_media_buy request
    Then the response contains error code RATE_LIMITED
    And Google Ad Manager received no order and no line item
    And Google Ad Manager was asked once for the user it signs in as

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

  # GAM approves an order only once it has forecast its line items, and refuses with
  # ForecastError.NO_FORECAST_YET until then (Ad Manager API v202608). The buyer already has its
  # answer, so the seller asks again in the background, for the buyer that created the buy, while
  # GAM cannot approve the order yet: the booking's ask and two in the background, the first of
  # which GAM refuses too. create_media_buy.mdx (v3.2.7) requires the synchronous success to be a
  # booked buy; it does not grade the ad server's own approval. On e2e the configured network
  # answers for itself, so its forecast cannot be stated.
  @T-UC-002-local-gam-order-approved-after-forecast @extension
  Scenario: An order Google Ad Manager cannot approve yet is asked again until its forecast is ready, and approved
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And Google Ad Manager refuses the first two approvals of an order with "ForecastError.NO_FORECAST_YET"
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    When the seller's background approval of the order ends
    Then Google Ad Manager holds the order it created as approved
    And Google Ad Manager was asked three times to approve the order it created

  # The background approval records each ask on its job, and a failed approval reports the asks it
  # made, on the job and in the buyer's webhook. Here GAM cannot approve the order yet on the
  # booking's ask and on the background's first two, and declines it on the third
  # (OrderActionError.CANNOT_APPROVE_COMPANY_CREDIT_STATUS_NOT_ACTIVE, Ad Manager API v202608). The
  # approval webhook is this seller's own notification; the storyboard runner does not grade it.
  # On e2e the configured network answers for itself.
  @T-UC-002-local-gam-order-approval-refused-in-background @extension
  Scenario: An order Google Ad Manager declines in the background reports the background's asks on the failed job and in the buyer's webhook
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the buyer registers a webhook with the create, and its endpoint answers
    And Google Ad Manager refuses the first three approvals of an order with "ForecastError.NO_FORECAST_YET", and the fourth with "OrderActionError.CANNOT_APPROVE_COMPANY_CREDIT_STATUS_NOT_ACTIVE"
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    When the seller's background approval of the order ends
    Then Google Ad Manager was asked four times to approve the order it created
    And the seller recorded the approval of the order it created as failed after 3 attempts
    And the buyer was told by webhook that the approval of the order it created failed after 3 attempts

  # GAM's settings can require the seller's approval of every buy (manual_approval_required).
  # The seller decides that once, before the ad server is asked: the buy waits for the seller's
  # approval, and once the seller approves it GAM books the order and is asked once to approve
  # it, with no background approval. GAM itself decides nothing about the seller's approval. The
  # seller's approval rule is ungraded by the storyboard runner.
  @T-UC-002-local-gam-manual-approval-decided-by-seller @extension
  Scenario: A buy for a seller whose GAM settings require approval waits for the seller, and is booked in GAM once approved
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the seller's Google Ad Manager settings require its approval of every buy
    When the Buyer Agent sends the create_media_buy request
    Then the response status should be "submitted"
    And Google Ad Manager received no order and no line item
    When the seller approves the media buy
    Then Google Ad Manager holds the order it created as approved
    And Google Ad Manager was asked once to approve the order it created
    And the seller started no background approval of the order

  # GAM refusing the booking's own approval of a buy the seller created at once is not asked again.
  # The create still succeeds: the seller committed and the order exists. The approval runs once
  # the buy is stored, and the refusal fails the stored buy, which get_media_buys reads as
  # rejected: "Media buy was declined by the seller after creation" (enums/media-buy-status.json @
  # 3.2.7). So a buyer with no webhook sees the refusal, and the failed approval webhook, sent after
  # the buy is failed, names a buy the buyer can read. The seller also records the approval as a
  # failed order_approval job, as when the background approval gives up. GAM declines the order
  # itself here (OrderActionError.CANNOT_APPROVE_COMPANY_CREDIT_STATUS_NOT_ACTIVE, Ad Manager API
  # v202608). The approval webhook is this seller's own notification; the storyboard runner does
  # not grade it. On e2e the configured network answers for itself.
  @T-UC-002-local-gam-order-approval-refused-on-booking @extension
  Scenario: A buy whose GAM order Google Ad Manager refuses to approve on booking reads as rejected, and the buyer is told after the buy is stored
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the buyer registers a webhook with the create, and its endpoint answers
    And Google Ad Manager refuses the first approval of an order with "OrderActionError.CANNOT_APPROVE_COMPANY_CREDIT_STATUS_NOT_ACTIVE"
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    And Google Ad Manager was asked once to approve the order it created
    And the seller recorded the approval of the order it created as failed
    And the buyer was told by webhook that the approval of the order it created failed
    And the seller held the media buy as failed when the webhook reached the buyer
    When the Buyer Agent calls get_media_buys for the media buy it just created
    Then the included entry should expose the same media_buy_id and status "rejected"

  @T-UC-002-local-gam-order-approval-refused-on-booking-no-webhook @extension
  Scenario: A buy whose GAM order Google Ad Manager refuses to approve on booking reads as rejected for a buyer that registered no webhook
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And Google Ad Manager refuses the first approval of an order with "OrderActionError.CANNOT_APPROVE_COMPANY_CREDIT_STATUS_NOT_ACTIVE"
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    And Google Ad Manager was asked once to approve the order it created
    And the seller recorded the approval of the order it created as failed
    When the Buyer Agent calls get_media_buys for the media buy it just created
    Then the included entry should expose the same media_buy_id and status "rejected"

  # The booking's approval runs only on a stored buy. A create that books its order and then
  # cannot store the buy rolls back, so the seller neither asks GAM to approve that order nor
  # tells the buyer anything about its approval. GAM would refuse the approval if asked, which
  # would send the failed approval webhook. On e2e the configured network numbers its own orders.
  # The code: the pinned enum has no INTERNAL_ERROR, and no code names "booked, but not stored".
  # A seller-side failure the buyer cannot fix and a retry can clear (the retry books a new
  # order under a new id) is SERVICE_UNAVAILABLE: enums/error-code.json @ 3.2.7 (SDK-bundled
  # adcp/_schemas/3.2/enums/error-code.json:135) "Seller service is temporarily unavailable.
  # Retry with exponential backoff. Recovery: transient.", and docs/snippets/
  # compliance-error-codes.mdx @ v3.2.7:115 "| `SERVICE_UNAVAILABLE` | transient | retry with
  # exponential backoff |". CONFIGURATION_ERROR is a misconfigured deployment (same file :415),
  # which this is not. create_media_buy.mdx @ v3.2.7 "Error Handling" lists no code for it.
  # Ungraded at 3.2.14: the storyboards that expect SERVICE_UNAVAILABLE from a seller grade the
  # buyer's handling of it (specialisms/buyer-recovery, specialisms/orchestrator-multi-agent,
  # both track media_buy_buyer).
  @T-UC-002-local-gam-order-approval-not-asked-on-rollback @extension
  Scenario: A create that books its GAM order but cannot store the buy asks no approval and sends no approval webhook
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the buyer registers a webhook with the create, and its endpoint answers
    And Google Ad Manager refuses the first approval of an order with "OrderActionError.CANNOT_APPROVE_COMPANY_CREDIT_STATUS_NOT_ACTIVE"
    And the seller already stores a buy under "9100001", the id Google Ad Manager gives its next order
    When the Buyer Agent sends the create_media_buy request
    Then the operation should fail with error code "SERVICE_UNAVAILABLE"
    And Google Ad Manager created one order, "9100001"
    And Google Ad Manager was asked to approve no order
    And the buyer was told nothing by webhook about the approval of an order

  # A refusal GAM will not change by being asked again (any reason but one it may clear, such as
  # NO_FORECAST_YET) ends the seller's approval of a held buy at the first ask: the approval fails,
  # and no background approval asks again. The seller's approval rule is ungraded by the
  # storyboard runner. On e2e the configured network answers for itself.
  @T-UC-002-local-gam-order-approval-refused-on-approval @extension
  Scenario: A held buy whose GAM order Google Ad Manager refuses to approve fails the seller's approval at the first ask
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the tenant requires manual approval
    And Google Ad Manager refuses the first approval of an order with "OrderActionError.CANNOT_APPROVE_COMPANY_CREDIT_STATUS_NOT_ACTIVE"
    When the Buyer Agent sends the create_media_buy request
    Then the response status should be "submitted"
    When the seller approves the media buy
    Then the seller's approval fails with error code "SERVICE_UNAVAILABLE"
    And Google Ad Manager was asked once to approve the order it created
    And the seller started no background approval of the order

  # An approval GAM never answered is no refusal: the googleads client lets the transport's own
  # failure through (requests' ReadTimeout or ConnectionError, not a SOAP fault), and the seller
  # asks again, which is safe because GAM answers an order it already approved as approved. The
  # seller's approval rule is ungraded by the storyboard runner. On e2e the configured network
  # answers for itself.
  @T-UC-002-local-gam-order-approval-unanswered-on-approval @extension
  Scenario Outline: A held buy whose first GAM approval gets no answer is asked again and approved - <failure>
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the tenant requires manual approval
    And the first approval of an order sent to Google Ad Manager <failure>
    When the Buyer Agent sends the create_media_buy request
    Then the response status should be "submitted"
    When the seller approves the media buy
    Then Google Ad Manager holds the order it created as approved
    And Google Ad Manager was asked twice to approve the order it created
    And the seller started no background approval of the order

    Examples:
      | failure              |
      | times out            |
      | drops the connection |

  # An approval that changes nothing (numChanges 0 from OrderService.performOrderAction) is GAM
  # acting on no order. That is an order it approved already, as after an earlier approval whose
  # reply was lost, or one it would not act on, such as a draft. The seller reads the order's
  # status and books the buy only for an order GAM shows approved; a draft is asked again. The
  # seller's approval rule is ungraded by the storyboard runner. On e2e the configured network
  # answers for itself.
  @T-UC-002-local-gam-order-approval-no-change @extension
  Scenario Outline: A held buy whose GAM approval changes nothing is booked only once GAM shows its order approved - <case>
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the tenant requires manual approval
    And <first approval>
    When the Buyer Agent sends the create_media_buy request
    Then the response status should be "submitted"
    When the seller approves the media buy
    Then Google Ad Manager holds the order it created as approved
    And Google Ad Manager was asked twice to approve the order it created
    And the seller started no background approval of the order

    Examples:
      | case                 | first approval                                                                                     |
      | still a draft        | Google Ad Manager changes nothing on the first approval of an order, which it still holds as a draft |
      | approved, reply lost | Google Ad Manager approves the first approval of an order, but its reply never arrives             |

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
  # Ungraded at 3.2.14: no storyboard under dist/compliance/3.2.14/ grades a seller emitting it.
  @T-UC-002-local-gam-native-template-refused @extension
  Scenario: A product whose native_style_id is not a GAM id refuses the buy, and nothing is written to GAM
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001", with product settings '{"native_style_id": "abc"}'
    When the Buyer Agent sends the create_media_buy request
    Then the request is refused on the wire with code "CONFIGURATION_ERROR" recovery "terminal" naming field "native_style_id"
    And no media buy is persisted for the tenant
    And Google Ad Manager received no order and no line item

  # The same refusal when the seller's approval is what books the buy: GAM's pre-booking check
  # refuses it, nothing was booked, and the buy still awaits approval, so the seller can retry
  # once the product's configuration is fixed. That the buy stays pending is the seller's own
  # approval rule, ungraded by the storyboard runner.
  @T-UC-002-local-gam-native-template-refused-on-approval @extension
  Scenario: A held buy on a product whose native_style_id is not a GAM id is refused at the seller's approval, and the buy still awaits approval
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001", with product settings '{"native_style_id": "abc"}'
    And the tenant requires manual approval
    When the Buyer Agent sends the create_media_buy request
    Then the response status should be "submitted"
    When the seller approves the media buy
    Then the seller's approval fails with error code "CONFIGURATION_ERROR" naming field "native_style_id"
    And the media buy still awaits approval
    And Google Ad Manager received no order and no line item

  # One precedence in the pre-booking check: a buy the base checks refuse is answered with
  # their problems, whatever its product stores and whether or not it names creatives. GAM
  # sells no CPCV, which the buyer can correct (VALIDATION_ERROR, correctable, naming the
  # pricing option); the product's native_style_id is read once a request passes those checks.
  @T-UC-002-local-gam-base-problems-precede-setting-refusal @extension
  Scenario: A buy on a pricing model GAM does not sell is told so, also when its product stores a setting GAM cannot take
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller's guaranteed products have pricing options:
      | product_id | pricing_option_id | pricing_model | fixed_price | floor_price |
      | prod_a     | cpcv_usd_fixed    | cpcv          | 0.05        |             |
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001", with product settings '{"native_style_id": "abc"}'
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
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001", with product settings '{"custom_targeting_keys": {"groups": "not-a-list"}}'
    When the Buyer Agent sends the create_media_buy request
    Then the request is refused on the wire with code "CONFIGURATION_ERROR" recovery "terminal" naming field "custom_targeting_keys"
    And no media buy is persisted for the tenant
    And Google Ad Manager received no order and no line item

  @T-UC-002-local-gam-custom-targeting-refused-on-approval @extension
  Scenario: A held buy on a product whose custom_targeting_keys GAM cannot take is refused at the seller's approval, and the buy still awaits approval
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001", with product settings '{"custom_targeting_keys": {"groups": "not-a-list"}}'
    And the tenant requires manual approval
    When the Buyer Agent sends the create_media_buy request
    Then the response status should be "submitted"
    When the seller approves the media buy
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
