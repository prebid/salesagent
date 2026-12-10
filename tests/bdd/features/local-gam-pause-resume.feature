# Hand-authored feature — not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# What it grades: what a Google Ad Manager seller does in GAM when a buyer pauses and resumes
# with update_media_buy. AdCP 3.2.7 update_media_buy.mdx defines `paused` on a package as
# "Pause/resume specific package (`true` = paused, `false` = active)", and on the media buy as
# "Pause/resume entire media buy (`true` = paused, `false` = active)". A buyer who is answered
# with a success expects the package to stop serving, and to serve again after the resume.
#
# Google Ad Manager's LineItem.status is read-only ("This attribute is readonly"); the way to
# change it is LineItemService.performLineItemAction with PauseLineItems or ResumeLineItems. A
# status written through updateLineItems is accepted and ignored, so a seller that writes it
# answers "paused" while the line item keeps serving. These scenarios read the line item back
# from the network after each update.
#
# No conformance storyboard step observes the ad server, so this is ungraded there. The real
# GoogleAdManager adapter runs, and only Google's SOAP client is stood in.
#
# Transports: a2a, mcp and rest. On e2e the tenant sells on the GAM network the environment
# configures and the line item is read back from it (tests/harness/gam_network.py); what a
# real network keeps no record of (the actions it received, an update it did not receive)
# is declared there with its own reason (GamSellerMixin).
#
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/update_media_buy.mdx
Feature: A Google Ad Manager seller pauses and resumes the buyer's line item (local)

  @T-UC-003-local-gam-pause-resume-package @extension
  Scenario: A package the buyer pauses and then resumes is paused and then resumed in Google Ad Manager
    Given the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the buyer holds a buy booked in Google Ad Manager as order "6000005" in status "active" whose package "pkg-live" is line item "5000005" accepting 300x250
    And Google Ad Manager's order is approved and line item "5000005" has active creatives
    When the Buyer Agent pauses package "pkg-live" of the buy
    Then the response should succeed
    And Google Ad Manager holds line item "5000005" as PAUSED
    When the Buyer Agent resumes package "pkg-live" of the buy
    Then the response should succeed
    And Google Ad Manager holds line item "5000005" as READY
    And the seller holds package "pkg-live" and the buy unpaused

  @T-UC-003-local-gam-pause-resume-buy @extension
  Scenario: A buy the buyer pauses and then resumes is paused and then resumed in Google Ad Manager
    Given the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the buyer holds a buy booked in Google Ad Manager as order "6000006" in status "active" whose package "pkg-live" is line item "5000006" accepting 300x250
    And Google Ad Manager's order is approved and line item "5000006" has active creatives
    When the Buyer Agent pauses the buy
    Then the response should succeed
    And the wire media_buy_status should be "paused"
    And Google Ad Manager holds line item "5000006" as PAUSED
    When the Buyer Agent resumes the buy
    Then the response should succeed
    And the wire media_buy_status should be "active"
    And Google Ad Manager holds line item "5000006" as READY
    And the seller holds package "pkg-live" and the buy unpaused

  # INVALID_STATE is correctable in the pinned update_media_buy Error Handling and
  # compliance error catalog. Vendor reason mapping is ungraded upstream.
  @T-UC-003-local-gam-resume-no-creatives @extension
  Scenario Outline: A resume without active creatives is a correctable state refusal
    Given the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the buyer holds a buy booked in Google Ad Manager as order "6000007" in status "active" whose package "pkg-live" is line item "5000007" accepting 300x250
    And Google Ad Manager's order is approved and line item "5000007" has no active creatives
    When the Buyer Agent pauses <target>
    Then the response should succeed
    And Google Ad Manager holds line item "5000007" as PAUSED
    When the Buyer Agent resumes <target>
    Then the error code should be "INVALID_STATE"
    And the error recovery should be "correctable"
    And the wire envelope should not carry the marker "LineItemOperationError.HAS_NO_ACTIVE_CREATIVES"
    And Google Ad Manager holds line item "5000007" as PAUSED

    Examples:
      | target                         |
      | package "pkg-live" of the buy   |
      | the buy                        |

  @T-UC-003-local-gam-pause-unapproved @extension
  Scenario Outline: An action on an unapproved order is a correctable state refusal
    Given the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the buyer holds a buy booked in Google Ad Manager as order "6000008" in status "active" whose package "pkg-live" is line item "5000008" accepting 300x250
    And Google Ad Manager's order is unapproved and line item "5000008" has no active creatives
    When the Buyer Agent pauses <target>
    Then the error code should be "INVALID_STATE"
    And the error recovery should be "correctable"
    And the wire envelope should not carry the marker "LineItemOperationError.NOT_APPLICABLE"
    And the refused action leaves package "pkg-live" and GAM line item "5000008" unchanged

    Examples:
      | target                         |
      | package "pkg-live" of the buy   |
      | the buy                        |
