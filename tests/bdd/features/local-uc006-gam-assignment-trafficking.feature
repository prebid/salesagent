# Hand-authored feature — not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# What it grades: a creative assigned to a package of a buy booked in Google Ad Manager
# reaches the line item that package was booked as, through sync_creatives or the seller's
# approval of the creative, once; and an assignment GAM cannot take is reported as an
# assignment error. local-gam-seller.feature grades a buy booked at create.
#
# AdCP 3.2.7:
# - creative/sync-creatives-response.json: assigned_to lists "Package IDs this creative was
#   successfully assigned to"; assignment_errors holds "Assignment errors by package ID".
# - docs/creative/task-reference/sync_creatives.mdx: "Assignments are at the request level,
#   mapping creative IDs to package IDs. Standalone creative agents that do not manage media
#   buys ignore this field" (a sales agent acts on them); dry_run is "rehearse this exact sync
#   operation without applying it".
# - core/assets/html-asset.json: "Inline HTML content asset", the markup in `content`. GAM
#   serves markup as a ThirdPartyCreative's `snippet`.
# - formats/canonical/display_tag.json `sizes`: "The buyer's third-party tag must render at one
#   of the listed sizes; the seller picks which size to request at impression time."
# Ungraded by the storyboard runner.
#
# Transports: a2a, mcp and rest with the real gam.Adapter adapter over a stand-in SOAP
# client. On e2e the tenant
# sells on the GAM network the environment configures, and each GAM Then reads it back
# (tests/harness/gam_network.py); a Given the configured network cannot be made into
# declares that with its own reason (GamSellerMixin).
#
# @source repo=adcp ref=v3.2.7 path=docs/creative/task-reference/sync_creatives.mdx
# @source repo=adcp ref=v3.2.7 path=static/schemas/source/creative/sync-creatives-response.json
# @source repo=adcp ref=v3.2.7 path=static/schemas/source/core/error.json
# @source repo=adcp ref=v3.2.7 path=static/schemas/source/formats/canonical/display_tag.json
Feature: UC-006 a Google Ad Manager seller traffics assigned creatives onto its booked line items (local)

  Background:
    Given the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the creative agent serves the reference creative formats
    And the tenant has approval_mode "auto-approve"
    And the buyer holds a buy booked in Google Ad Manager as order "6000001" whose package "pkg-banner-a" is line item "5000001" accepting 300x250

  @T-UC-006-local-gam-assignment-traffics
  Scenario: A synced creative assigned to a booked package is created in GAM and placed on its line item
    Given the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-banner-a"
    When the Buyer Agent syncs the creative with assignments
    Then creative "cr-banner" is assigned to package "pkg-banner-a"
    And Google Ad Manager created one image creative for advertiser "3000001" showing "https://example.com/banner.png"
    And Google Ad Manager associated that creative with line items "5000001"

  # sync_creatives records the creative agent's preview link as an HTML creative's URL. The
  # markup is what GAM serves; the preview page is not sent to GAM as an image.
  #
  # The package is booked on a product that sells the HTML format. An assignment is checked
  # against the formats the package was booked on, never against the product as it is now
  # (creative/tracker-execution-contracts.mdx, v3.2.7: "Package assignment and
  # create_media_buy revalidate the selected manifest against the immutable package
  # snapshot"), so adding the format to the product after booking would not admit it.
  @T-UC-006-local-gam-html-creative
  Scenario: An HTML creative is created in GAM as a third-party creative whose snippet is its markup
    Given the buyer holds a buy booked in Google Ad Manager as order "6000010" whose package "pkg-html" is line item "5000013" accepting 300x250, on a product selling '{"format_ids": [{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250_image"}, {"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250_html"}]}'
    And the buyer holds an approved 300x250 HTML creative "cr-html" with markup "<div>Example ad</div>", recorded with the creative agent's preview link "https://preview.example.com/cr-html" as its URL
    When the Buyer Agent references library creative "cr-html", without resending it, assigned to package "pkg-html"
    Then creative "cr-html" is assigned to package "pkg-html"
    And Google Ad Manager created one third-party creative for advertiser "3000001" whose snippet is "<div>Example ad</div>" and which names no image URL
    And Google Ad Manager associated that creative with line items "5000013"

  @T-UC-006-local-gam-weighted-assignment
  Scenario: A weighted assignment puts its line item on manual rotation and carries the weight
    Given the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-banner-a" with weight 40
    When the Buyer Agent syncs the creative with assignments
    Then creative "cr-banner" is assigned to package "pkg-banner-a"
    And Google Ad Manager holds line item "5000001" on manual creative rotation
    And Google Ad Manager associated that creative with line item "5000001" at weight 40

  @T-UC-006-local-gam-assignment-refused
  Scenario: A package whose line item cannot take the creative's size is reported in assignment_errors
    Given the buyer holds a buy booked in Google Ad Manager as order "6000003" whose package "pkg-leader" is line item "5000003" accepting 728x90
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-leader"
    When the Buyer Agent syncs the creative with assignments
    Then creative "cr-banner" reports package "pkg-leader" in assignment_errors and not in assigned_to
    And Google Ad Manager created no creative

  # GAM is asked again when the assignment is sent again: that it holds the creative from
  # another package does not place the creative on this one. The line item takes 728x90 only,
  # and what the refusal is depends on what the package's product accepts (AdCP 3.2.7):
  # - 300x250 only (display_300x250_image): no creative the product accepts can serve on the
  #   line item, so the buyer has no lever; @T-UC-002-local-gam-creative-size-mismatch refuses
  #   it CONFIGURATION_ERROR at create (F2, PR #2582 review). On sync that code reaches no entry.
  #   adcp/_schemas/3.2/enums/error-code.json:136, CONFIGURATION_ERROR: "Wire placement. The
  #   deployment cannot produce a success artifact, so sellers MUST flip transport-level failure
  #   markers (HTTP 5xx, MCP `isError: true`, A2A `failed`)";
  #   adcp/_schemas/3.2/creative/sync-creatives-response.json:26: "Items with action='failed'
  #   indicate per-item validation/processing failures, not operation-level failures." The
  #   assignment committed before GAM was asked, so the request does not fail either: the
  #   package's assignment_errors message is the whole report (same file, :140-146, "Assignment
  #   errors by package ID"), and the entry of the referenced creative, which this sync did not
  #   change, stays unchanged.
  # - one image option accepting 300x250 and 728x90: a 728x90 image would serve, so the size
  #   refusal carries its own per-item code, CREATIVE_SIZE_MISMATCH: "The submitted creative
  #   dimensions do not match any size accepted by the selected packages ... Recovery:
  #   correctable".
  @T-UC-006-local-gam-refused-assignment-resent
  Scenario Outline: A refused assignment of a creative GAM already holds is refused again when re-sent - <product accepts>
    Given the buyer holds a buy booked in Google Ad Manager as order "6000003" whose package "pkg-leader" is line item "5000003" accepting 728x90, on a product selling '<product formats>'
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-banner-a"
    When the Buyer Agent references library creative "cr-banner", without resending it, assigned to package "pkg-leader"
    Then creative "cr-banner" reports package "pkg-leader" in assignment_errors and not in assigned_to
    When the Buyer Agent references library creative "cr-banner", without resending it, assigned to package "pkg-leader"
    Then creative "cr-banner" reports package "pkg-leader" in assignment_errors and not in assigned_to
    And the creatives entry for "cr-banner" has action "<action>"
    And <entry errors>
    And Google Ad Manager associated that creative with line items "5000001"

    Examples:
      | product accepts    | product formats                                                                                                                                                         | action    | entry errors                                                                           |
      | 300x250 only       | {"format_ids": [{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250_image"}]}                                                               | unchanged | the creatives entry for "cr-banner" omits the "errors" field                           |
      | 300x250 and 728x90 | {"format_options": [{"format_kind": "image", "format_option_id": "image_multi", "params": {"sizes": [{"width": 300, "height": 250}, {"width": 728, "height": 90}]}}]} | failed    | creative "cr-banner" failed with error CREATIVE_SIZE_MISMATCH and recovery correctable |

  # A fault in GAM is not fixed by changing the request. core/error.json: correctable is "fix
  # the request and resend (invalid field, budget too low, creative rejected)", and transient is
  # "retry after delay (rate limit, service unavailable, timeout)". The refused package's row
  # stays, and GAM keeps the association it made: a re-send pushes the same assignment again,
  # and GAM is asked which it holds. A network that refuses API access is the seller's
  # configuration, CONFIGURATION_ERROR, which reaches no entry for the reason the scenario above
  # quotes: the packages' assignment_errors are the report.
  @T-UC-006-local-gam-refusal-keeps-its-code
  Scenario Outline: GAM refusing one association is reported in assignment_errors, not as a request error - <reason>
    Given the buyer holds a buy booked in Google Ad Manager as order "6000007" whose package "pkg-two-a" is line item "5000007" accepting 300x250 and package "pkg-two-b" is line item "5000008" accepting 300x250
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-banner-a"
    And Google Ad Manager refuses associations on line item "5000008" with "<reason>"
    When the Buyer Agent references library creative "cr-banner", without resending it, assigned to packages "pkg-two-a, pkg-two-b"
    Then creative "cr-banner" reports package "pkg-two-a" in assignment_errors and not in assigned_to
    And creative "cr-banner" reports package "pkg-two-b" in assignment_errors and not in assigned_to
    And the creatives entry for "cr-banner" has action "<action>"
    And <entry errors>
    And Google Ad Manager associated that creative with line items "5000001, 5000007"

    Examples:
      | reason                                          | action    | entry errors                                                               |
      | QuotaError.EXCEEDED_QUOTA                       | failed    | creative "cr-banner" failed with error RATE_LIMITED and recovery transient |
      | AuthenticationError.NETWORK_API_ACCESS_DISABLED | unchanged | the creatives entry for "cr-banner" omits the "errors" field               |

  # Every push starts by reading the order's line items, ahead of the per-creative work.
  @T-UC-006-local-gam-read-refusal-keeps-its-code
  Scenario: GAM refusing the push's first read answers its fault's own code, not a request error
    Given the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-banner-a"
    And the buyer holds a buy booked in Google Ad Manager as order "6000002" whose package "pkg-banner-b" is line item "5000002" accepting 300x250
    And Google Ad Manager refuses to read the order's line items with "QuotaError.EXCEEDED_QUOTA"
    When the Buyer Agent references library creative "cr-banner", without resending it, assigned to package "pkg-banner-b"
    Then creative "cr-banner" reports package "pkg-banner-b" in assignment_errors and not in assigned_to
    And creative "cr-banner" failed with error RATE_LIMITED and recovery transient
    And Google Ad Manager associated that creative with line items "5000001"

  # AdCP 3.2.7 sync_creatives.mdx, best practice 6 (Active delivery protection): "Creatives
  # assigned to active, non-paused packages cannot be updated or deleted via delete_missing."
  # Its error table names INVALID_STATE for that, "Pause the package first, or create a new
  # creative version". It does not say whether the refusal is per item or for the whole request.
  # This seller answers per creative, and what it refuses is a content change.
  @T-UC-006-local-gam-active-delivery-refused
  Scenario: A content change to a creative on an active, non-paused package is refused on that creative and reaches no ad server
    Given the buyer holds a buy booked in Google Ad Manager as order "6000005" in status "active" whose package "pkg-live" is line item "5000005" accepting 300x250
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-live"
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner-v2.png" assigned to package "pkg-live"
    When the Buyer Agent syncs the creative with assignments
    Then creative "cr-banner" failed with error INVALID_STATE and recovery correctable
    And Google Ad Manager created one image creative for advertiser "3000001" showing "https://example.com/banner.png"
    And Google Ad Manager associated that creative with line items "5000005"

  @T-UC-006-local-gam-active-delivery-unchanged
  Scenario: Sending a creative on an active, non-paused package again with the same content is not refused
    Given the buyer holds a buy booked in Google Ad Manager as order "6000005" in status "active" whose package "pkg-live" is line item "5000005" accepting 300x250
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-live"
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-live"
    When the Buyer Agent syncs the creative with assignments
    Then creative "cr-banner" is assigned to package "pkg-live"

  # The creative a pending_creatives buy waits for is under review, so the row holds it there:
  # an approved creative on a booked buy moves the buy out of pending_creatives, by its flight.
  @T-UC-006-local-gam-active-delivery-not-delivering
  Scenario Outline: A content change to a creative on a package that is not delivering is accepted - <state>
    Given the tenant has approval_mode "<mode>"
    And the buyer holds a buy booked in Google Ad Manager as order "6000005" in status "<status>" whose package "pkg-live" is line item "5000005" accepting 300x250
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-live"
    And the buyer has <paused> package "pkg-live" of the buy
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner-v2.png" assigned to package "pkg-live"
    When the Buyer Agent syncs the creative with assignments
    Then creative "cr-banner" is assigned to package "pkg-live"

    Examples:
      | state          | mode          | status            | paused |
      | paused package | auto-approve  | active            | paused |
      | paused buy     | auto-approve  | paused            | left   |
      | before start   | auto-approve  | pending_start     | left   |
      | no creatives   | require-human | pending_creatives | left   |

  # sync_creatives.mdx: "A different revision with changed content enters review", and "prior
  # approval does not transfer to changed content". The content the seller approved is what goes
  # to GAM, into the creative GAM already holds on that line item (CreativeService.updateCreatives;
  # Creative.id "is required for updates"): no second creative and no second association. Approving
  # it again sends nothing more. Nobody has tried updateCreatives against real GAM.
  @T-UC-006-local-gam-approved-change-updates-in-place
  Scenario Outline: Approving a changed creative updates the creative GAM holds, in place - <state>
    Given the buyer holds a buy booked in Google Ad Manager as order "6000005" in status "<status>" whose package "pkg-live" is line item "5000005" accepting 300x250
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-live"
    And the buyer has <paused> package "pkg-live" of the buy
    And the tenant has approval_mode "require-human"
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner-v2.png" assigned to package "pkg-live"
    When the seller approves creative "cr-banner"
    Then Google Ad Manager holds one creative, showing "https://example.com/banner-v2.png"
    And Google Ad Manager associated that creative with line items "5000005"
    When the seller approves creative "cr-banner"
    Then Google Ad Manager still holds that creative as it last read it, unmodified

    Examples:
      | state          | status        | paused |
      | paused package | active        | paused |
      | paused buy     | paused        | left   |
      | before start   | pending_start | left   |

  # Under review, the change has not gone anywhere: sync_creatives.mdx, "prior approval does not
  # transfer", so the seller's approval is what sends it. Nor does the old content serve meanwhile:
  # "The prior revision is not kept serving during review", and "A revised creative under re-review
  # is ineligible for delivery like any other pending_review creative until it re-reaches approved".
  # GAM's LineItemCreativeAssociation status INACTIVE: "the associated Creative is ineligible for
  # being served". The seller's approval updates the creative and makes its associations ACTIVE
  # again. Nobody has tried the association action against real GAM.
  @T-UC-006-local-gam-change-under-review-held
  Scenario Outline: A changed creative under the seller's review stops serving at GAM, and serves again on approval - <state>
    Given the buyer holds a buy booked in Google Ad Manager as order "6000005" in status "<status>" whose package "pkg-live" is line item "5000005" accepting 300x250
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-live"
    And the buyer has <paused> package "pkg-live" of the buy
    And the tenant has approval_mode "require-human"
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner-v2.png" assigned to package "pkg-live"
    When the Buyer Agent syncs the creative with assignments
    Then Google Ad Manager holds one creative, showing "https://example.com/banner.png"
    And Google Ad Manager holds that creative on line items "5000005" as not serving
    When the seller approves creative "cr-banner"
    Then Google Ad Manager holds one creative, showing "https://example.com/banner-v2.png"
    And Google Ad Manager holds that creative on line items "5000005" as serving
    And Google Ad Manager was asked to stop serving that creative, then to serve it again

    Examples:
      | state          | status        | paused |
      | before start   | pending_start | left   |
      | paused package | active        | paused |

  # A changed creative under review stops serving at the ad server, on every line item it serves
  # on, whatever happened to the product of one of its buys: "The prior revision is not kept
  # serving during review" (sync_creatives.mdx v3.2.7). The buy whose product the seller removed
  # reaches no ad server, and the hold skips it without stopping: it holds the creative through
  # the other buy, and GAM holds a creative on every line item it is associated with. A hold that
  # stopped at the unreached buy would leave both line items serving.
  @T-UC-006-local-gam-change-under-review-held-beside-removed-product
  Scenario: A changed creative under review stops serving at GAM when one of its buys lost its product
    Given the buyer holds a buy booked in Google Ad Manager as order "6000016" in status "pending_start" whose package "pkg-kept" is line item "5000016" accepting 300x250
    And the buyer holds a buy booked in Google Ad Manager as order "6000017" in status "pending_start" whose package "pkg-gone" is line item "5000017" accepting 300x250, on a product selling '{"format_ids": [{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250_image"}]}'
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to packages "pkg-kept, pkg-gone"
    And the seller deletes the product of package "pkg-gone"
    And the tenant has approval_mode "require-human"
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner-v2.png" assigned to package "pkg-kept"
    When the Buyer Agent syncs the creative with assignments
    Then Google Ad Manager holds one creative, showing "https://example.com/banner.png"
    And Google Ad Manager holds that creative on line items "5000016, 5000017" as not serving

  # The same obligation when the account of one of its buys is suspended. The hold acts for the
  # buyer that sent the change, on the seller's ad server, so the state of a buy the creative is
  # assigned to does not stop it.
  @T-UC-006-local-gam-change-under-review-held-beside-suspended-account
  Scenario: A changed creative under review stops serving at GAM when the account of one of its buys is suspended
    Given the buyer holds a buy booked in Google Ad Manager as order "6000018" in status "pending_start" whose package "pkg-kept" is line item "5000018" accepting 300x250
    And the buyer holds a buy booked in Google Ad Manager as order "6000019" in status "pending_start" whose package "pkg-suspended" is line item "5000019" accepting 300x250
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to packages "pkg-kept, pkg-suspended"
    And the account of the buyer's buy with package "pkg-suspended" is suspended
    And the tenant has approval_mode "require-human"
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner-v2.png" assigned to package "pkg-kept"
    When the Buyer Agent syncs the creative with assignments
    Then Google Ad Manager holds one creative, showing "https://example.com/banner.png"
    And Google Ad Manager holds that creative on line items "5000018, 5000019" as not serving

  # The same obligation when the creative's only buy reaches no ad server, or it has no buy left.
  # GAM keeps a creative's associations until it is told otherwise, so in both states below the
  # prior revision goes on serving. "The prior revision is not kept serving during review"
  # (sync_creatives.mdx v3.2.7 :275) names no state that ends the obligation. The hold reaches the
  # ad server through the creative's buys and their products, so neither state reaches it. A
  # deleted product is a strict expected failure against its issue (tests/bdd/conftest.py
  # _XFAIL_TAGS). A removed assignment stopped serving when it was removed, so there is nothing
  # left to hold. The buyer sends the change alone and assigns it nowhere.

  # The buy's product was deleted, so the buy reaches no adapter. #2483 archives products instead
  # of deleting them, and the buy keeps reaching its adapter.
  @T-UC-006-local-gam-change-under-review-held-product-deleted
  Scenario: A changed creative under review stops serving at GAM when its only buy's product was deleted
    Given the buyer holds a buy booked in Google Ad Manager as order "6000031" in status "pending_start" whose package "pkg-only" is line item "5000031" accepting 300x250, on a product selling '{"format_ids": [{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250_image"}]}'
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-only"
    And the seller deletes the product of package "pkg-only"
    And the tenant has approval_mode "require-human"
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner-v2.png"
    When the Buyer Agent syncs the creative with assignments
    Then Google Ad Manager holds one creative, showing "https://example.com/banner.png"
    And Google Ad Manager holds that creative on line items "5000031" as not serving

  # The buyer removed the creative from its last package, so the creative has no buy. The removal
  # is update_media_buy.mdx's remove_creative (v3.2.7), "Creative omitted from ...
  # packages[].creative_assignments on a replacement payload", and the seller stopped the creative
  # on that package's line item at the ad server when it accepted the removal (#2944).
  @T-UC-006-local-gam-change-under-review-held-assignment-removed
  Scenario: A changed creative under review stops serving at GAM after it was removed from its last package
    Given the buyer holds a buy booked in Google Ad Manager as order "6000031" in status "pending_start" whose package "pkg-only" is line item "5000031" accepting 300x250, on a product selling '{"format_ids": [{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250_image"}]}'
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-only"
    And the buyer removed creative "cr-banner" from package "pkg-only"
    And the tenant has approval_mode "require-human"
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner-v2.png"
    When the Buyer Agent syncs the creative with assignments
    Then Google Ad Manager holds one creative, showing "https://example.com/banner.png"
    And Google Ad Manager holds that creative on line items "5000031" as not serving

  # Removing a creative from one package stops it on that package's line item and nowhere else:
  # update_media_buy.mdx (v3.2.7) remove_creative omits the creative from that package's
  # replacement payload, and the creative's other assignments stand (#2944). Assigned to that
  # package again, the creative serves there again: the push turns on the association GAM kept
  # turned off. The two buys are separate orders, so the push to one does not reach the other.
  @T-UC-006-local-gam-removed-assignment-serves-again-once-reassigned
  Scenario: A creative removed from one package stops serving only there, and serves there again once it is assigned back
    Given the buyer holds a buy booked in Google Ad Manager as order "6000052" in status "pending_start" whose package "pkg-kept" is line item "5000052" accepting 300x250
    And the buyer holds a buy booked in Google Ad Manager as order "6000053" in status "pending_start" whose package "pkg-removed" is line item "5000053" accepting 300x250
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to packages "pkg-kept, pkg-removed"
    And the buyer removed creative "cr-banner" from package "pkg-removed"
    When the Buyer Agent references library creative "cr-banner", without resending it, assigned to package "pkg-removed"
    Then Google Ad Manager holds one creative, showing "https://example.com/banner.png"
    And Google Ad Manager holds that creative on line items "5000052, 5000053" as serving

  # A creative the buyer archives keeps serving where it is already assigned, and the ad server is
  # told nothing. enums/creative-status.json (AdCP 3.2.7) makes no archived creative ineligible for
  # delivery (it says that of suspended alone): archived "is excluded from default queries" and
  # "Archived creatives retain their data". sync_creatives.mdx :150 refuses delete_missing on a
  # creative an active, non-paused package delivers, so this buy has not started. Archive is
  # archived_at beside the review state, which stays approved, so the buy's approval and
  # activation still see a creative cleared to serve.
  @T-UC-006-local-gam-archived-creative-keeps-serving
  Scenario: A creative the buyer archives keeps serving on the line item it is assigned to, and GAM is told nothing
    Given the buyer holds a buy booked in Google Ad Manager as order "6000061" in status "pending_start" whose package "pkg-kept" is line item "5000061" accepting 300x250
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-kept"
    When the Buyer Agent archives creative "cr-banner", replacing the library without it
    Then the creatives entry for "cr-banner" has action "deleted"
    And the library creative "cr-banner" is archived
    And the library creative "cr-banner" keeps its review state "approved"
    And Google Ad Manager holds one creative, showing "https://example.com/banner.png"
    And Google Ad Manager holds that creative on line items "5000061" as serving

  # An archived creative takes no new work: assigning it to a package is refused INVALID_STATE
  # ("Operation is not permitted for the resource's current status", enums/error-code.json), the
  # rule create_media_buy and update_media_buy apply too, and GAM is asked to create nothing.
  @T-UC-006-local-gam-archived-creative-not-newly-assigned
  Scenario: An archived creative assigned to a package is refused, and GAM creates nothing
    Given the buyer holds a buy booked in Google Ad Manager as order "6000060" in status "pending_start" whose package "pkg-new" is line item "5000060" accepting 300x250, on a product selling '{"format_ids": [{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250_image"}, {"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250_html"}]}'
    And the buyer holds an approved 300x250 HTML creative "cr-html" with markup "<div>Example ad</div>", recorded with the creative agent's preview link "https://preview.example.com/cr-html" as its URL
    And the Buyer Agent archives creative "cr-html", replacing the library without it
    When the Buyer Agent references library creative "cr-html", without resending it, assigned to package "pkg-new"
    Then the response contains error code INVALID_STATE
    And the error recovery should be "correctable"
    And Google Ad Manager created no creative

  # The buyer unarchives a creative by resending it through sync_creatives
  # (enums/creative-event-reason-code.json, AdCP 3.2.7, seller_archive: "unarchive via
  # sync_creatives if the creative is needed again; no content change required"). It is back in its
  # review state, the result reports the status change, and it can be assigned again.
  @T-UC-006-local-gam-archived-creative-resent-unarchived
  Scenario: Resending an archived creative unarchives it, and it can be assigned again
    Given the buyer holds a buy booked in Google Ad Manager as order "6000062" in status "pending_start" whose package "pkg-again" is line item "5000062" accepting 300x250
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png"
    And the Buyer Agent archives creative "cr-banner", replacing the library without it
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-again"
    When the Buyer Agent syncs the creative with assignments
    Then the creatives entry for "cr-banner" has action "updated"
    And the library creative "cr-banner" is not archived
    And the library creative "cr-banner" keeps its review state "approved"
    And Google Ad Manager holds that creative on line items "5000062" as serving

  # The hold acts for the sync's caller on the account the request names: the creative's buys on
  # that account, through their products' adapters (owner ruling 2026-12-23). Every piece of state
  # "is scoped to the account that owns it" (docs/building/by-layer/L1/security.mdx v3.2.7 :280), so
  # a buy of the creative on another of the buyer's accounts is not reached, and its line item goes
  # on serving at GAM. The buyer sends the change alone, on its default account, and assigns it
  # nowhere.
  @T-UC-006-local-gam-change-under-review-held-only-on-request-account
  Scenario: A changed creative under review is not held through a buy on another account of the buyer's
    Given the buyer holds a buy booked in Google Ad Manager as order "6000041" in status "pending_start" whose package "pkg-other" is line item "5000041" accepting 300x250
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-other"
    And the account of the buyer's buy with package "pkg-other" is active
    And the tenant has approval_mode "require-human"
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner-v2.png"
    When the Buyer Agent syncs the creative with assignments
    Then Google Ad Manager holds one creative, showing "https://example.com/banner.png"
    And Google Ad Manager holds that creative on line items "5000041" as serving

  # The push of a creative assigned to a buy that reaches no ad server, because the buy's product
  # was deleted. The push is refused and the ad server is asked nothing. The assignment committed
  # before the push, so the request does not fail: sync-creatives-response.json (v3.2.7) :140-146,
  # "Assignment errors by package ID", reports the package. A deleted product is the seller's
  # configuration, CONFIGURATION_ERROR, which reaches no entry (see
  # @T-UC-006-local-gam-refused-assignment-resent), so the package's assignment_errors message is
  # the whole report. Interim, as on main for every push failure (#2381): the assignment row is
  # written before the push and kept, so list_creatives reads it back; the refusal moves ahead of
  # the write when the run re-checks the buy per task (#2903, #2904). Every Then reads the wire
  # or the GAM network, so it runs on every transport; the -no-request sibling below grades that
  # the push was not made at all.
  @T-UC-006-local-gam-push-to-unreached-buy-refused
  Scenario: A creative assigned to a buy whose product was deleted is reported in assignment_errors, and GAM creates no creative
    Given the buyer holds a buy booked in Google Ad Manager as order "6000020" in status "pending_start" whose package "pkg-unreached" is line item "5000020" accepting 300x250, on a product selling '{"format_ids": [{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250_image"}, {"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250_html"}]}'
    And the seller deletes the product of package "pkg-unreached"
    And the buyer holds an approved 300x250 HTML creative "cr-html" with markup "<div>Example ad</div>", recorded with the creative agent's preview link "https://preview.example.com/cr-html" as its URL
    When the Buyer Agent references library creative "cr-html", without resending it, assigned to package "pkg-unreached"
    Then creative "cr-html" reports package "pkg-unreached" in assignment_errors and not in assigned_to
    And the creatives entry for "cr-html" has action "unchanged"
    And the creatives entry for "cr-html" omits the "errors" field
    And Google Ad Manager created no creative
    And list_creatives reports creative "cr-html" assigned to package "pkg-unreached" of the buy it booked

  # A request reaches only the buys of the account it names. docs/building/by-layer/L1/security.mdx
  # (v3.2.7) :280: "Every piece of state — media buys, creatives, idempotency cache entries,
  # session IDs, governance tokens — is scoped to the account that owns it", and "the `account` on
  # the request is what billing relationship the call is acting on. Isolation requires both
  # checks." A package of a buy on another of the buyer's accounts is therefore not found, with the
  # code sync_creatives.mdx :1052 gives a package it cannot find, PACKAGE_NOT_FOUND, and :286 forbids
  # an answer that tells it from an absent one. The other account's own state does not show: a
  # suspended one answers the same. A sandbox one matters most: the request names a production
  # account, and sandbox.mdx :232 allows a sandbox buy no call to the live ad server.
  #
  # sync_creatives is atomic (sync-creatives-request.json: "'strict' fails entire sync on any
  # validation error"), so the creative sent beside the assignment is not stored either. Ungraded
  # by the storyboards.
  @T-UC-006-local-gam-assignment-outside-the-requests-account
  Scenario Outline: An assignment to a package of a buy outside the request's account is refused, and nothing is written - <buy>
    Given the buyer holds a buy booked in Google Ad Manager as order "6000020" in status "pending_start" whose package "pkg-elsewhere" is line item "5000020" accepting 300x250, on a product selling '{"format_ids": [{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250_image"}, {"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250_html"}]}'
    And <the buy's account>
    And the buyer holds an approved 300x250 HTML creative "cr-html" with markup "<div>Example ad</div>", recorded with the creative agent's preview link "https://preview.example.com/cr-html" as its URL
    When the Buyer Agent references library creative "cr-html", without resending it, assigned to package "pkg-elsewhere"
    Then the response contains error code <code>
    And the error recovery should be "<recovery>"
    And Google Ad Manager created no creative
    And list_creatives lists no creative "cr-html-unassigned"
    And list_creatives reports creative "cr-html" assigned to no package

    Examples:
      | buy                   | the buy's account                                                                     | code                | recovery    |
      | another account       | the account of the buyer's buy with package "pkg-elsewhere" is active                 | PACKAGE_NOT_FOUND   | correctable |
      | a suspended account   | the account of the buyer's buy with package "pkg-elsewhere" is suspended              | PACKAGE_NOT_FOUND   | correctable |
      | a sandbox account     | the account of the buyer's buy with package "pkg-elsewhere" is active, and a sandbox  | PACKAGE_NOT_FOUND   | correctable |

  # The push that is not made. The scenarios above show the refusal on the wire. For the account
  # rows the request is refused (PACKAGE_NOT_FOUND) and no assignment is stored, and a push
  # follows only a stored assignment. For the deleted product the sync reports the package in
  # assignment_errors with the entry unchanged, and a push GAM took would have assigned it; a GAM
  # refusal the seller classifies CONFIGURATION_ERROR reads the same on the wire, as both causes
  # share one wording. This sibling counts the requests the seller made of the in-process
  # stand-in network, which only the in-process transports can read (a real GAM network keeps no
  # record of the requests it served).
  @T-UC-006-local-gam-push-to-unreached-buy-refused-no-request
  Scenario Outline: A creative assigned to a buy the request does not reach asks GAM nothing - <cause>
    Given the buyer holds a buy booked in Google Ad Manager as order "6000020" in status "pending_start" whose package "pkg-unreached" is line item "5000020" accepting 300x250, on a product selling '{"format_ids": [{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250_image"}, {"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250_html"}]}'
    And <what happened to the buy>
    And the buyer holds an approved 300x250 HTML creative "cr-html" with markup "<div>Example ad</div>", recorded with the creative agent's preview link "https://preview.example.com/cr-html" as its URL
    When the Buyer Agent references library creative "cr-html", without resending it, assigned to package "pkg-unreached"
    Then Google Ad Manager was asked nothing after the seller sold through it

    Examples:
      | cause             | what happened to the buy                                                             |
      | product deleted   | the seller deletes the product of package "pkg-unreached"                            |
      | another account   | the account of the buyer's buy with package "pkg-unreached" is active                |
      | account suspended | the account of the buyer's buy with package "pkg-unreached" is suspended             |
      | sandbox account   | the account of the buyer's buy with package "pkg-unreached" is active, and a sandbox |

  # A creative on a buy on a sandbox account is never held at the seller's live ad server:
  # docs/media-buy/advanced-topics/sandbox.mdx (v3.2.7) :232 "MUST NOT make real ad platform API
  # calls". Two requests can change such a creative. One names the sandbox account, and "Once a
  # request references a sandbox account, the entire request is treated as sandbox" (:11), so the
  # hold reaches the simulating adapter. The other names the buyer's production account and resends
  # the creative without assigning it: every buy of the creative is on a sandbox account, so there
  # is nothing of it to hold at the live ad server. The creative is one GAM already holds and
  # serves on a live line item outside the creative's buys. GAM holds a creative by
  # deactivating every association of it (DeactivateLineItemCreativeAssociations by creative
  # id), so a hold that reached the live ad server would leave that line item not serving it.
  # The Then reads the association GAM holds, so it grades the hold on every transport; the
  # -no-request siblings below grade that GAM was asked nothing at all.
  @T-UC-006-local-gam-change-under-review-held-on-sandbox-buy
  Scenario: A changed creative under review, sent and assigned on a sandbox account, is accepted, and GAM keeps serving it
    Given the buyer holds a buy on a sandbox account, which the seller's simulator booked as order "sim-order-1" in status "pending_start", whose package "pkg-sandbox" is line item "sim-line-1"
    And the buyer holds a buy booked in Google Ad Manager as order "6000030" in status "pending_start" whose package "pkg-live" is line item "5000030" accepting 300x250
    And the buyer's 300x250 image creative "cr-banner" showing "https://prebid.org/banner.png", already held by Google Ad Manager as creative "7000001", is assigned to package "pkg-sandbox"
    And Google Ad Manager serves creative "7000001" on line item "5000030"
    And the tenant has approval_mode "require-human"
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner-v2.png" assigned to package "pkg-sandbox"
    And the request names the account of the buyer's buy with package "pkg-sandbox"
    When the Buyer Agent syncs the creative with assignments
    Then creative "cr-banner" is assigned to package "pkg-sandbox"
    And Google Ad Manager still serves creative "7000001" on line item "5000030"

  @T-UC-006-local-gam-change-under-review-held-only-sandbox-buys
  Scenario: A changed creative under review whose only buy is on a sandbox account, sent on a production account, is accepted, and GAM keeps serving it
    Given the buyer holds a buy on a sandbox account, which the seller's simulator booked as order "sim-order-1" in status "pending_start", whose package "pkg-sandbox" is line item "sim-line-1"
    And the buyer holds a buy booked in Google Ad Manager as order "6000030" in status "pending_start" whose package "pkg-live" is line item "5000030" accepting 300x250
    And the buyer's 300x250 image creative "cr-banner" showing "https://prebid.org/banner.png", already held by Google Ad Manager as creative "7000001", is assigned to package "pkg-sandbox"
    And Google Ad Manager serves creative "7000001" on line item "5000030"
    And the tenant has approval_mode "require-human"
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner-v2.png"
    When the Buyer Agent syncs the creative with assignments
    Then the creatives entry for "cr-banner" has action "updated"
    And Google Ad Manager still serves creative "7000001" on line item "5000030"

  # The hold that is not sent to GAM. It counts the requests the seller made of the in-process
  # stand-in network, which only the in-process transports can read (a real GAM network keeps no
  # record of the requests it served).
  @T-UC-006-local-gam-change-under-review-held-on-sandbox-buy-no-request
  Scenario: A changed creative under review, sent and assigned on a sandbox account, is held without asking GAM anything
    Given the buyer holds a buy on a sandbox account, which the seller's simulator booked as order "sim-order-1" in status "pending_start", whose package "pkg-sandbox" is line item "sim-line-1"
    And the buyer's 300x250 image creative "cr-banner" showing "https://prebid.org/banner.png", already held by Google Ad Manager as creative "7000001", is assigned to package "pkg-sandbox"
    And the tenant has approval_mode "require-human"
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner-v2.png" assigned to package "pkg-sandbox"
    And the request names the account of the buyer's buy with package "pkg-sandbox"
    When the Buyer Agent syncs the creative with assignments
    Then creative "cr-banner" is assigned to package "pkg-sandbox"
    And Google Ad Manager was asked nothing after the seller sold through it

  @T-UC-006-local-gam-change-under-review-held-only-sandbox-buys-no-request
  Scenario: A changed creative under review whose only buy is on a sandbox account, sent on a production account, asks GAM nothing
    Given the buyer holds a buy on a sandbox account, which the seller's simulator booked as order "sim-order-1" in status "pending_start", whose package "pkg-sandbox" is line item "sim-line-1"
    And the buyer's 300x250 image creative "cr-banner" showing "https://prebid.org/banner.png", already held by Google Ad Manager as creative "7000001", is assigned to package "pkg-sandbox"
    And the tenant has approval_mode "require-human"
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner-v2.png"
    When the Buyer Agent syncs the creative with assignments
    Then the creatives entry for "cr-banner" has action "updated"
    And Google Ad Manager was asked nothing after the seller sold through it

  # The same content sent again under review is not a revision: nothing enters review, and GAM
  # keeps serving it.
  @T-UC-006-local-gam-unchanged-under-review-serves
  Scenario: Sending a creative again unchanged under the seller's review leaves it serving at GAM
    Given the buyer holds a buy booked in Google Ad Manager as order "6000005" in status "pending_start" whose package "pkg-live" is line item "5000005" accepting 300x250
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-live"
    And the tenant has approval_mode "require-human"
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-live"
    When the Buyer Agent syncs the creative with assignments
    Then Google Ad Manager was asked to change no association's serving
    And Google Ad Manager holds that creative on line items "5000005" as serving

  # An auto-approving seller clears the change at sync, so the sync that carries the assignment sends it.
  @T-UC-006-local-gam-auto-approved-change-updates-in-place
  Scenario: A changed creative an auto-approving seller clears at sync updates the creative GAM holds, in place
    Given the buyer holds a buy booked in Google Ad Manager as order "6000005" in status "pending_start" whose package "pkg-live" is line item "5000005" accepting 300x250
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-live"
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner-v2.png" assigned to package "pkg-live"
    When the Buyer Agent syncs the creative with assignments
    Then creative "cr-banner" is assigned to package "pkg-live"
    And Google Ad Manager holds one creative, showing "https://example.com/banner-v2.png"
    And Google Ad Manager associated that creative with line items "5000005"

  # The update GAM refused is still owed: the next push sends it, once GAM takes updates again.
  @T-UC-006-local-gam-refused-update-sent-again
  Scenario: An update GAM refuses leaves the package in assignment_errors, and is sent again on the re-send
    Given the buyer holds a buy booked in Google Ad Manager as order "6000005" in status "pending_start" whose package "pkg-live" is line item "5000005" accepting 300x250
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-live"
    And Google Ad Manager refuses to update creatives with "QuotaError.EXCEEDED_QUOTA"
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner-v2.png" assigned to package "pkg-live"
    When the Buyer Agent syncs the creative with assignments
    Then creative "cr-banner" reports package "pkg-live" in assignment_errors and not in assigned_to
    And Google Ad Manager holds one creative, showing "https://example.com/banner.png"
    When Google Ad Manager takes creative updates again
    And the Buyer Agent references library creative "cr-banner", without resending it, assigned to package "pkg-live"
    Then creative "cr-banner" is assigned to package "pkg-live"
    And Google Ad Manager holds one creative, showing "https://example.com/banner-v2.png"
    And Google Ad Manager associated that creative with line items "5000005"

  # An assignment row on another buyer's buy, written before #2417 scoped the package lookup,
  # reaches no ad server, so nothing is delivering it.
  @T-UC-006-local-gam-active-delivery-other-buyers-package
  Scenario: A content change to a creative assigned only to another buyer's active package is accepted
    Given another buyer of the seller holds a buy booked in Google Ad Manager as order "6000006" in status "active" whose package "pkg-other-live" is line item "5000006" accepting 300x250
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png", which a sync from before #2417 assigned to the other buyer's package "pkg-other-live"
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner-v2.png"
    When the Buyer Agent syncs the creative with assignments
    Then the response should include the creative with action "updated"

  # One buy, two packages, two line items on one order. A sync is pushed once per buy with
  # the packages it names.
  @T-UC-006-local-gam-two-packages-one-sync
  Scenario: One sync assigning a creative to two packages of a buy creates it once and places it on both line items
    Given the buyer holds a buy booked in Google Ad Manager as order "6000007" whose package "pkg-two-a" is line item "5000007" accepting 300x250 and package "pkg-two-b" is line item "5000008" accepting 300x250
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to packages "pkg-two-a, pkg-two-b"
    When the Buyer Agent syncs the creative with assignments
    Then creative "cr-banner" is assigned to packages "pkg-two-a, pkg-two-b"
    And Google Ad Manager created one image creative for advertiser "3000001" showing "https://example.com/banner.png"
    And Google Ad Manager associated that creative with line items "5000007, 5000008"

  # The refused assignment keeps its row, so the buyer can send it again. A sync that names
  # the buy's other package pushes that package only: the refused one is not sent with it.
  @T-UC-006-local-gam-sync-pushes-named-packages-only
  Scenario: A sync naming one package of a buy does not push the sibling package GAM refused earlier
    Given the buyer holds a buy booked in Google Ad Manager as order "6000008" whose package "pkg-two-banner" is line item "5000009" accepting 300x250 and package "pkg-two-leader" is line item "5000010" accepting 728x90
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-two-leader"
    When the Buyer Agent syncs the creative with assignments
    Then creative "cr-banner" reports package "pkg-two-leader" in assignment_errors and not in assigned_to
    And Google Ad Manager created no creative
    When the Buyer Agent references library creative "cr-banner", without resending it, assigned to package "pkg-two-banner"
    Then creative "cr-banner" is assigned to package "pkg-two-banner"
    And Google Ad Manager created one image creative for advertiser "3000001" showing "https://example.com/banner.png"
    And Google Ad Manager associated that creative with line items "5000009"

  # A creative id is the buyer's own choice, unique only among that buyer's creatives.
  @T-UC-006-local-gam-other-buyers-creative-id
  Scenario: Another buyer's creative under the same id is not the one sent to GAM
    Given another buyer of the seller holds an approved 300x250 image creative "cr-banner" showing "https://example.com/other-buyer.png"
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-banner-a"
    When the Buyer Agent syncs the creative with assignments
    Then creative "cr-banner" is assigned to package "pkg-banner-a"
    And Google Ad Manager created one image creative for advertiser "3000001" showing "https://example.com/banner.png"
    And Google Ad Manager associated that creative with line items "5000001"

  # sync_creatives answers an assignment to another buyer's package as a package that does not
  # exist (#2417). Nothing of it reaches that buyer's line item.
  @T-UC-006-local-gam-other-buyers-package
  Scenario: An assignment to another buyer's booked package sends nothing to GAM
    Given another buyer of the seller holds a buy booked in Google Ad Manager as order "6000004" whose package "pkg-other-buyer" is line item "5000004" accepting 300x250
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-other-buyer" with weight 40
    When the Buyer Agent syncs the creative with assignments
    Then the response contains error code PACKAGE_NOT_FOUND
    And Google Ad Manager created no creative
    And Google Ad Manager changed no line item

  # The seller's approval traffics a creative onto a buy as that buy's owner. The assignment
  # row sync_creatives wrote on another buyer's live buy before #2417 is not that owner's.
  @T-UC-006-local-gam-approval-other-buyers-buy
  Scenario: Approving a creative assigned to another buyer's live buy sends nothing to GAM
    Given the tenant has approval_mode "require-human"
    And another buyer of the seller holds a buy booked in Google Ad Manager as order "6000006" in status "active" whose package "pkg-other-live" is line item "5000006" accepting 300x250
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png", which a sync from before #2417 assigned to the other buyer's package "pkg-other-live"
    When the seller approves creative "cr-banner"
    Then Google Ad Manager created no creative
    And Google Ad Manager changed no line item

  # A buy the seller has not approved has no line item yet. Its creatives are sent when the
  # seller approves the buy.
  @T-UC-006-local-gam-unbooked-package
  Scenario: An assignment to a package not yet booked in GAM is assigned and sends nothing to GAM
    Given the buyer holds a buy awaiting the seller's approval, not booked in Google Ad Manager, with package "pkg-unbooked"
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-unbooked"
    When the Buyer Agent syncs the creative with assignments
    Then creative "cr-banner" is assigned to package "pkg-unbooked"
    And Google Ad Manager created no creative

  # The seller approved the buy while its creative was under review, so nothing of it is in
  # GAM. Approving the creative books the buy, and the creative goes onto the line item GAM
  # created for its package (#2378).
  @T-UC-006-local-gam-approval-books-held-buy
  Scenario: Approving the creative an unbooked buy waits for books the buy and places the creative on its line item
    Given the tenant has approval_mode "require-human"
    And the buyer holds a buy the seller approved and holds for its creatives, not booked in Google Ad Manager, with package "pkg-unbooked"
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-unbooked"
    When the seller approves creative "cr-banner"
    Then Google Ad Manager created one image creative for advertiser "3000001" showing "https://example.com/banner.png"
    And Google Ad Manager associated each creative it created with the line item it created

  # A record written before GAM's id had its own key holds the buyer's id as the ad server's
  # (#2247). That id is not one GAM has, so the creative is created.
  @T-UC-006-local-gam-buyer-id-not-read-as-gams
  Scenario: A creative recorded with the buyer's own id as the ad server's is created in GAM
    Given the buyer holds an approved 300x250 image creative "cr-banner" showing "https://example.com/banner.png", recorded with its own id as the ad server's
    When the Buyer Agent references library creative "cr-banner", without resending it, assigned to package "pkg-banner-a"
    Then creative "cr-banner" is assigned to package "pkg-banner-a"
    And Google Ad Manager created one image creative for advertiser "3000001" showing "https://example.com/banner.png"
    And Google Ad Manager associated that creative with line items "5000001"

  @T-UC-006-local-gam-creative-reused
  Scenario: A creative already in GAM is placed on a second package's line item, not created again
    Given the buyer holds a buy booked in Google Ad Manager as order "6000002" whose package "pkg-banner-b" is line item "5000002" accepting 300x250
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-banner-a"
    When the Buyer Agent references library creative "cr-banner", without resending it, assigned to package "pkg-banner-b"
    Then creative "cr-banner" is assigned to package "pkg-banner-b"
    And Google Ad Manager created one image creative for advertiser "3000001" showing "https://example.com/banner.png"
    And Google Ad Manager associated that creative with line items "5000001, 5000002"

  # A display_tag creative takes its size from the line item it serves on (display_tag.json
  # `sizes`, quoted above), so GAM created it at the first package's size.
  # LineItemCreativeAssociation.sizes "Overrides the value set for Creative.size", so the second
  # package's association states its own size; one stating none serves the creative at the
  # first package's size (BG-01, PR #2582 review).
  @T-UC-006-local-gam-held-creative-other-size
  Scenario: A creative GAM holds at one package's size is placed on a package of another size at that package's size
    Given the buyer holds a buy booked in Google Ad Manager as order "6000009" whose package "pkg-tag-banner" is line item "5000011" accepting 300x250 and package "pkg-tag-leader" is line item "5000012" accepting 728x90, on a product selling '{"format_options": [{"format_kind": "display_tag", "format_option_id": "tag_url_multi", "params": {"sizes": [{"width": 300, "height": 250}, {"width": 728, "height": 90}], "supported_delivery_types": ["tag_url"], "slots": [{"asset_group_id": "serving_tag", "asset_type": "display_tag", "required": true}]}}]}'
    And the buyer's creative "cr-tag", approved, a display_tag carrying the tag URL "https://ads.example.com/tag.js?slot=9", is assigned to package "pkg-tag-banner" of the live media buy
    When the Buyer Agent references library creative "cr-tag", without resending it, assigned to package "pkg-tag-banner"
    Then creative "cr-tag" is assigned to package "pkg-tag-banner"
    When the Buyer Agent references library creative "cr-tag", without resending it, assigned to package "pkg-tag-leader"
    Then creative "cr-tag" is assigned to package "pkg-tag-leader"
    And Google Ad Manager created that creative at size 300x250
    And Google Ad Manager serves that creative on line item "5000011" at sizes "300x250" only
    And Google Ad Manager serves that creative on line item "5000012" at sizes "728x90" only

  @T-UC-006-local-gam-dry-run-stays-local
  Scenario: A dry-run sync of an assignment sends nothing to GAM
    Given the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-banner-a" as a dry run
    When the Buyer Agent syncs the creative with assignments
    Then creative "cr-banner" is assigned to package "pkg-banner-a"
    And Google Ad Manager created no creative

  @T-UC-006-local-gam-pending-creative-held
  Scenario: A creative awaiting the seller's review is assigned but not sent to GAM
    Given the tenant has approval_mode "require-human"
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-banner-a"
    When the Buyer Agent syncs the creative with assignments
    Then creative "cr-banner" is assigned to package "pkg-banner-a"
    And Google Ad Manager created no creative

  # Approving it a second time finds it on the line item and sends no second association.
  # The id the approval records is GAM's own: the later assignment places that creative on
  # the second line item instead of creating it again.
  @T-UC-006-local-gam-approval-on-live-buy
  Scenario: Approving a creative held back from a live buy places it on the buy's line item and records GAM's id
    Given the tenant has approval_mode "require-human"
    And the buyer holds a buy booked in Google Ad Manager as order "6000005" in status "active" whose package "pkg-live" is line item "5000005" accepting 300x250
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-live"
    When the seller approves creative "cr-banner"
    Then Google Ad Manager created one image creative for advertiser "3000001" showing "https://example.com/banner.png"
    And Google Ad Manager associated that creative with line items "5000005"
    When the seller approves creative "cr-banner"
    Then Google Ad Manager associated that creative with line items "5000005"
    When the Buyer Agent references library creative "cr-banner", without resending it, assigned to package "pkg-banner-a"
    Then creative "cr-banner" is assigned to package "pkg-banner-a"
    And Google Ad Manager created one image creative for advertiser "3000001" showing "https://example.com/banner.png"
    And Google Ad Manager associated that creative with line items "5000005, 5000001"

  # The push after the seller approves a creative acts as the buy's owner on the buy's account,
  # through an ad server the buy reaches. A buy whose account is suspended, or whose product the
  # seller deleted, gives it neither, so the seller refuses the push before GAM is asked
  # (docs/design/ad-server-boundary.md, Work outside a request). The approval itself stands, and
  # the assignment stays for a later push. The seller's answer names the creative, the buy and
  # the refusal's code, from enums/error-code.json (AdCP 3.2.7): ACCOUNT_SUSPENDED, "Account has
  # been suspended", and CONFIGURATION_ERROR, the seller's own configuration (a product gone from
  # under a live buy). Every Then reads the seller's answer, the GAM network or the seller's
  # stored creative, so it runs on every transport.
  @T-UC-006-local-gam-approval-push-refused
  Scenario Outline: Approving a creative held back from a live buy that reaches no ad server tells the seller it was not pushed, and GAM creates nothing - <cause>
    Given the tenant has approval_mode "require-human"
    And the buyer holds a buy booked in Google Ad Manager as order "6000040" in status "pending_start" whose package "pkg-live" is line item "5000040" accepting 300x250, on a product selling '{"format_ids": [{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250_image"}]}'
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-live"
    And <what happened to the buy>
    When the seller approves creative "cr-banner"
    Then the seller's approval of creative "cr-banner" tells the seller it was not pushed to the live media buy, with code "<code>"
    And Google Ad Manager created no creative
    And creative "cr-banner" is stored as approved, with no Google Ad Manager creative recorded for it

    Examples:
      | cause             | what happened to the buy                                            | code                |
      | account suspended | the account of the buyer's buy with package "pkg-live" is suspended | ACCOUNT_SUSPENDED   |
      | product deleted   | the seller deletes the product of package "pkg-live"                | CONFIGURATION_ERROR |

  # The buyer re-sends the creative it already synced, with the same assignment. GAM is asked
  # and already holds the creative on that line item, so no creative and no association is
  # created again.
  @T-UC-006-local-gam-resend-no-second-creative
  Scenario: Re-sending a creative GAM already holds, with the same assignment, creates nothing in GAM
    Given the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-banner-a"
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-banner-a"
    When the Buyer Agent syncs the creative with assignments
    Then creative "cr-banner" is assigned to package "pkg-banner-a"
    And Google Ad Manager created one image creative for advertiser "3000001" showing "https://example.com/banner.png"
    And Google Ad Manager associated that creative with line items "5000001"

  # The assignment was stored while the creative was under review, so nothing was sent for it.
  # GAM holds the creative from another package; that does not place it on this one.
  @T-UC-006-local-gam-resend-unplaced-assignment
  Scenario: Re-sending an assignment GAM does not hold places the creative on that line item
    Given the buyer holds a buy booked in Google Ad Manager as order "6000002" whose package "pkg-banner-b" is line item "5000002" accepting 300x250
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-banner-a"
    And the tenant has approval_mode "require-human"
    And the buyer synced a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-banner-b"
    And the tenant has approval_mode "auto-approve"
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-banner-b"
    When the Buyer Agent syncs the creative with assignments
    Then creative "cr-banner" is assigned to package "pkg-banner-b"
    And Google Ad Manager created one image creative for advertiser "3000001" showing "https://example.com/banner.png"
    And Google Ad Manager associated that creative with line items "5000001, 5000002"


  # Association-only reuse consumes no bundle bytes. Expiring a buyer's original URL
  # cannot prevent placing the unchanged creative GAM already holds on another line item.
  @T-UC-006-local-gam-html5-reused-expired-bundle
  Scenario: An unchanged HTML5 creative is associated with another package after its bundle URL expires
    Given the buyer holds a buy booked in Google Ad Manager as order "6000021" whose package "pkg-html5-a" is line item "5000021" accepting 300x250 and package "pkg-html5-b" is line item "5000022" accepting 300x250, on a product selling '{"format_options": [{"format_kind": "html5", "format_option_id": "html5_300x250", "params": {"width": 300, "height": 250}}]}'
    And the buyer's creative "cr-reused-bundle", approved, an html5 creative bundled by the buyer's bundle host, with backup image "https://cdn.example.com/backup.png", is assigned to package "pkg-html5-a" of the live media buy
    When the Buyer Agent references library creative "cr-reused-bundle", without resending it, assigned to package "pkg-html5-a"
    Then creative "cr-reused-bundle" is assigned to package "pkg-html5-a"
    And Google Ad Manager created one HTML5 creative for advertiser "3000001" whose html5 asset is the buyer's zip bundle, in a file with a zip extension, and which names no image URL
    When the buyer's bundle host stops serving its bundle
    And the Buyer Agent references library creative "cr-reused-bundle", without resending it, assigned to package "pkg-html5-b"
    Then creative "cr-reused-bundle" is assigned to package "pkg-html5-b"
    And Google Ad Manager created one HTML5 creative for advertiser "3000001" whose html5 asset is the buyer's zip bundle, in a file with a zip extension, and which names no image URL
    And Google Ad Manager associated that creative with line items "5000021, 5000022"
