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
# GAM pauses and resumes only a line item of an approved order (LineItemOperationError.NOT_APPLICABLE
# otherwise), and resumes only one with an active creative association
# (LineItemOperationError.HAS_NO_ACTIVE_CREATIVES): prebid/salesagent#2636, probes 1a and 1b. A
# booked buy is therefore an approved order whose line item serves a creative (probe 2). A
# refused resume reaches the buyer as INVALID_STATE (enums/error-code.json: "The operation is
# not allowed in the resource's current state").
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
    When the Buyer Agent pauses package "pkg-live" of the buy
    Then the response should succeed
    And Google Ad Manager holds line item "5000005" as PAUSED
    When the Buyer Agent reads the booked buy back with get_media_buys
    Then get_media_buys reports package "pkg-live" with paused true
    When the Buyer Agent resumes package "pkg-live" of the buy
    Then the response should succeed
    And Google Ad Manager holds line item "5000005" as READY

  # @source repo=adcp ref=v3.2.7 path=dist/compliance/3.2.7/protocols/media-buy/state-machine.yaml pointer=/phases/state_transitions/resume_buy
  @T-UC-003-local-gam-pause-resume-buy @extension
  Scenario: A buy the buyer pauses and then resumes is paused and then resumed in Google Ad Manager
    Given the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the buyer holds a buy booked in Google Ad Manager as order "6000006" in status "active" whose package "pkg-live" is line item "5000006" accepting 300x250
    When the Buyer Agent pauses the buy
    Then the response should succeed
    And the wire media_buy_status should be "paused"
    And Google Ad Manager holds line item "5000006" as PAUSED
    When the Buyer Agent resumes the buy
    Then the response should succeed
    And the wire media_buy_status should be "active"
    And Google Ad Manager holds line item "5000006" as READY

  # The line item serves no creative, so GAM takes the pause and refuses the resume
  # (HAS_NO_ACTIVE_CREATIVES): the buyer reads INVALID_STATE, and the line item stays paused.
  @T-UC-003-local-gam-resume-no-creative @extension
  Scenario: A package whose line item serves no creative cannot be resumed, and the buyer reads INVALID_STATE
    Given the seller sells through Google Ad Manager as trafficker "2000001" on ad unit "4000001", and the buyer is its advertiser "3000001"
    And the buyer holds a buy booked in Google Ad Manager as order "6000007" in status "active" whose package "pkg-live" is line item "5000007" accepting 300x250, with no creative on its line item
    When the Buyer Agent pauses package "pkg-live" of the buy
    Then the response should succeed
    And Google Ad Manager holds line item "5000007" as PAUSED
    When the Buyer Agent resumes package "pkg-live" of the buy
    Then the error code should be "INVALID_STATE"
    And Google Ad Manager holds line item "5000007" as PAUSED
